import Foundation

/// Lightweight SSE client subscribing to `GET /api/events` on the local Hub daemon.
/// Reconnects with exponential backoff and passes `Last-Event-ID` only after the first live frame
/// so cold app launch never replays historical alert popups.
@MainActor
final class HubEventStream {
    private let baseURL: URL
    private let tokenProvider: () -> String?
    private let onEvent: @MainActor (String, Data, Int?) -> Void
    private let onConnectionChange: @MainActor (Bool) -> Void

    private let session: URLSession
    private var streamTask: Task<Void, Never>?
    private var lastEventId: Int?
    private var isConnected = false

    init(
        baseURL: URL,
        tokenProvider: @escaping () -> String?,
        onEvent: @escaping @MainActor (String, Data, Int?) -> Void,
        onConnectionChange: @escaping @MainActor (Bool) -> Void
    ) {
        self.baseURL = baseURL
        self.tokenProvider = tokenProvider
        self.onEvent = onEvent
        self.onConnectionChange = onConnectionChange

        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 60.0
        cfg.timeoutIntervalForResource = .greatestFiniteMagnitude
        cfg.httpShouldSetCookies = false
        self.session = URLSession(configuration: cfg)
    }

    func start() {
        guard streamTask == nil else { return }
        streamTask = Task { [weak self] in
            guard let self else { return }
            let backoffs: [UInt64] = [2, 4, 8, 16, 30]
            var attempt = 0

            while !Task.isCancelled {
                let opened = await self.runOnce()
                self.setConnected(false)
                if Task.isCancelled { break }
                if opened {
                    attempt = 0
                }
                let delaySec = backoffs[min(attempt, backoffs.count - 1)]
                attempt = min(attempt + 1, backoffs.count - 1)
                try? await Task.sleep(nanoseconds: delaySec * 1_000_000_000)
            }
        }
    }

    func stop() {
        streamTask?.cancel()
        streamTask = nil
        setConnected(false)
    }

    private func setConnected(_ connected: Bool) {
        guard isConnected != connected else { return }
        isConnected = connected
        onConnectionChange(connected)
    }

    private func runOnce() async -> Bool {
        let url = baseURL.appendingPathComponent("api/events")
        var req = URLRequest(url: url)
        req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        if let token = tokenProvider(), !token.isEmpty {
            req.setValue(token, forHTTPHeaderField: "X-AgentHub-Token")
        }
        if let lastEventId {
            req.setValue(String(lastEventId), forHTTPHeaderField: "Last-Event-ID")
        }

        do {
            let (bytes, resp) = try await session.bytes(for: req)
            guard let http = resp as? HTTPURLResponse, http.statusCode == 200 else {
                return false
            }

            var currentEvent = "message"
            var currentId: Int?
            var dataLines: [String] = []
            var receivedAnyFrame = false

            for try await rawLine in bytes.lines {
                if Task.isCancelled { break }

                let line = rawLine.hasSuffix("\r") ? String(rawLine.dropLast()) : rawLine

                if line.isEmpty {
                    if !dataLines.isEmpty {
                        let payload = dataLines.joined(separator: "\n")
                        let evName = currentEvent
                        let evId = currentId
                        if let evId {
                            self.lastEventId = evId
                        }
                        if !receivedAnyFrame {
                            receivedAnyFrame = true
                            self.setConnected(true)
                        }
                        if evName != "hello", let data = payload.data(using: .utf8) {
                            self.onEvent(evName, data, evId)
                        }
                    }
                    currentEvent = "message"
                    currentId = nil
                    dataLines.removeAll(keepingCapacity: true)
                    continue
                }

                if line.hasPrefix(":") {
                    // Heartbeat comment (`: ping`)
                    if !receivedAnyFrame {
                        receivedAnyFrame = true
                        self.setConnected(true)
                    }
                    continue
                }

                if line.hasPrefix("event:") {
                    currentEvent = line.dropFirst(6).trimmingCharacters(in: .whitespaces)
                } else if line.hasPrefix("id:") {
                    let rawId = line.dropFirst(3).trimmingCharacters(in: .whitespaces)
                    if let parsed = Int(rawId) {
                        currentId = parsed
                    }
                } else if line.hasPrefix("data:") {
                    let part = line.dropFirst(5)
                    if part.hasPrefix(" ") {
                        dataLines.append(String(part.dropFirst()))
                    } else {
                        dataLines.append(String(part))
                    }
                }
            }
            return receivedAnyFrame
        } catch {
            return false
        }
    }
}
