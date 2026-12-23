import Darwin
import Foundation

public enum TextEncoding {
    private static let unreserved: CharacterSet = {
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: "-._~")
        return allowed
    }()

    /// Encodes a value as a URL query component, leaving only unreserved characters bare.
    public static func queryComponent(_ text: String) -> String { encode(text) }

    /// Encodes one path segment for a custom-scheme URL.
    public static func pathComponent(_ text: String) -> String { encode(text) }

    private static func encode(_ text: String) -> String {
        text.addingPercentEncoding(withAllowedCharacters: unreserved) ?? text
    }
}

public enum DateParsing {
    private static let pattern = #"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?\s*(Z|[+-]\d{2}:?\d{2})?$"#
    private static let regex = try! NSRegularExpression(pattern: pattern)

    /// Accepts ISO-8601 (any number of fractional digits, with or without a zone),
    /// SQLite's `2026-12-19 06:48:35.883233+00:00`, or epoch seconds / milliseconds as text.
    public static func parse(_ raw: String) -> Date? {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return nil }
        if let number = Int64(text) { return epoch(number) }
        guard let match = regex.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)) else { return nil }

        func group(_ index: Int) -> String? {
            Range(match.range(at: index), in: text).map { String(text[$0]) }
        }

        var parts = DateComponents()
        parts.year = Int(group(1) ?? "")
        parts.month = Int(group(2) ?? "")
        parts.day = Int(group(3) ?? "")
        parts.hour = Int(group(4) ?? "")
        parts.minute = Int(group(5) ?? "")
        parts.second = Int(group(6) ?? "")
        if let fraction = group(7) {
            parts.nanosecond = Int((((Double("0." + fraction) ?? 0) * 1_000_000_000).rounded()))
        }
        parts.timeZone = zone(group(8) ?? "")
        return Calendar(identifier: .gregorian).date(from: parts)
    }

    /// Interprets an integer timestamp as epoch milliseconds or seconds.
    public static func epoch(_ value: Int64) -> Date {
        value > 10_000_000_000
            ? Date(timeIntervalSince1970: Double(value) / 1000)
            : Date(timeIntervalSince1970: Double(value))
    }

    /// A zone-less timestamp is treated as UTC.
    private static func zone(_ text: String) -> TimeZone {
        if text.isEmpty || text == "Z" { return TimeZone(secondsFromGMT: 0)! }
        let sign = text.hasPrefix("-") ? -1 : 1
        let digits = text.dropFirst().filter(\.isNumber)
        let hours = Int(digits.prefix(2)) ?? 0
        let minutes = Int(digits.dropFirst(2).prefix(2)) ?? 0
        return TimeZone(secondsFromGMT: sign * (hours * 3600 + minutes * 60))!
    }
}

public enum RelativeTime {
    private static let sameYear: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.dateFormat = "MM-dd HH:mm"
        return formatter
    }()

    private static let otherYear: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.dateFormat = "yyyy-MM-dd"
        return formatter
    }()

    private static let clock: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.dateFormat = "HH:mm"
        return formatter
    }()

    public static func string(from date: Date, now: Date = Date()) -> String {
        let elapsed = now.timeIntervalSince(date)
        if elapsed < 60 { return "刚刚" }
        if elapsed < 3600 { return "\(Int(elapsed / 60)) 分钟前" }

        let calendar = Calendar.current
        if calendar.isDate(date, inSameDayAs: now) { return "\(Int(elapsed / 3600)) 小时前" }
        if let yesterday = calendar.date(byAdding: .day, value: -1, to: now), calendar.isDate(date, inSameDayAs: yesterday) {
            return "昨天 \(clock.string(from: date))"
        }
        return calendar.component(.year, from: date) == calendar.component(.year, from: now)
            ? sameYear.string(from: date)
            : otherYear.string(from: date)
    }

    /// `今天 14:05` / `12-19 14:05`, used for quota reset times.
    public static func absolute(_ date: Date, now: Date = Date()) -> String {
        let calendar = Calendar.current
        let time = clock.string(from: date)
        if calendar.isDate(date, inSameDayAs: now) { return "今天 \(time)" }
        if let tomorrow = calendar.date(byAdding: .day, value: 1, to: now), calendar.isDate(date, inSameDayAs: tomorrow) {
            return "明天 \(time)"
        }
        return sameYear.string(from: date)
    }
}

public enum NumberFormatting {
    /// `9,876` below 10,000; `45.9 万` up to ten million; `7529 万` and `1.23 亿` above.
    public static func tokens(_ count: Int) -> String {
        switch count {
        case ..<10_000:
            return grouped(count)
        case ..<10_000_000:
            return compact(Double(count) / 10_000) + " 万"
        case ..<100_000_000:
            // Four significant digits at most, so a large count stays easy to read.
            let wan = Int((Double(count) / 10_000).rounded())
            return wan == 10_000 ? "1 亿" : "\(wan) 万"
        default:
            return compact(Double(count) / 100_000_000, digits: 2) + " 亿"
        }
    }

    /// `1,364`
    public static func grouped(_ count: Int) -> String {
        let digits = String(abs(count))
        var parts: [String] = []
        var end = digits.endIndex
        while end > digits.startIndex {
            let start = digits.index(end, offsetBy: -3, limitedBy: digits.startIndex) ?? digits.startIndex
            parts.insert(String(digits[start..<end]), at: 0)
            end = start
        }
        return (count < 0 ? "-" : "") + parts.joined(separator: ",")
    }

    /// `22.44` or `6.5` or `12`, without a trailing zero.
    public static func credits(_ value: Double) -> String {
        compact(value, digits: 2)
    }

    public static func dollars(_ value: Double) -> String {
        String(format: "$%.2f", value)
    }

    public static func percent(_ value: Double) -> String {
        String(format: "%.0f%%", value.rounded())
    }

    public static func percentPrecise(_ value: Double) -> String {
        String(format: "%.1f%%", value)
    }

    private static func compact(_ value: Double, digits: Int = 1) -> String {
        let text = String(format: "%.\(digits)f", value)
        return text.contains(".") ? text.replacingOccurrences(of: #"\.?0+$"#, with: "", options: .regularExpression) : text
    }
}

/// Last path component, tolerating trailing slashes.
public func basename(_ path: String) -> String {
    let trimmed = path.hasSuffix("/") ? String(path.dropLast()) : path
    let name = (trimmed as NSString).lastPathComponent
    return name.isEmpty ? path : name
}

public func trimmed(_ text: String?) -> String {
    (text ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
}

/// Trimmed text, or nil when there is nothing left.
public func nonEmpty(_ text: String?) -> String? {
    let value = trimmed(text)
    return value.isEmpty ? nil : value
}

enum JSONCoding {
    /// Decodes one JSON object; nil for anything malformed or not an object.
    static func decode(_ data: Data) -> [String: Any]? {
        (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }
}

/// First line of `text`, capped at `limit` characters, for turning a preview into a title.
public func firstLine(of text: String, limit: Int = 60) -> String? {
    let line = text.split(whereSeparator: \.isNewline).first.map(String.init) ?? ""
    let clean = line.trimmingCharacters(in: .whitespacesAndNewlines)
    return clean.isEmpty ? nil : String(clean.prefix(limit))
}

/// Memory-maps a text file and scans newline-delimited lines using C `memchr`, yielding raw byte
/// slices without copying skipped lines.
enum MappedLineScanner {
    /// Calls `body` for each line (without trailing `\n`). The buffer pointer is only valid for the
    /// duration of the call. Return `false` from `body` to stop scanning early.
    static func scan(url: URL, byteLimit: Int = 512 << 20, _ body: (UnsafeRawBufferPointer) -> Bool) throws {
        let data = try Data(contentsOf: url, options: .mappedIfSafe)
        guard !data.isEmpty else { return }
        let limit = min(data.count, byteLimit)
        data.withUnsafeBytes { raw in
            guard let base = raw.baseAddress else { return }
            var offset = 0
            while offset < limit {
                let remaining = limit - offset
                let lineStart = base.advanced(by: offset)
                if let nl = memchr(lineStart, 0x0A, remaining) {
                    let lineLen = lineStart.distance(to: nl)
                    let cont = body(UnsafeRawBufferPointer(start: lineStart, count: lineLen))
                    offset += lineLen + 1
                    if !cont { return }
                } else {
                    _ = body(UnsafeRawBufferPointer(start: lineStart, count: remaining))
                    return
                }
            }
        }
    }
}

/// Searches `haystack` for `needle` using C `memmem` without allocating.
@inline(__always)
func rawBufferFind(_ haystack: UnsafeRawBufferPointer, _ needle: [UInt8]) -> Int? {
    guard !needle.isEmpty, haystack.count >= needle.count, let hBase = haystack.baseAddress else { return nil }
    return needle.withUnsafeBytes { nRaw -> Int? in
        guard let nBase = nRaw.baseAddress,
              let hit = memmem(hBase, haystack.count, nBase, nRaw.count)
        else { return nil }
        return hBase.distance(to: hit)
    }
}

@inline(__always)
func rawBufferContains(_ haystack: UnsafeRawBufferPointer, _ needle: [UInt8]) -> Bool {
    rawBufferFind(haystack, needle) != nil
}

/// Exposes a raw line slice as a zero-copy `Data` valid only during `body`.
@inline(__always)
func withNoCopyData<R>(_ line: UnsafeRawBufferPointer, _ body: (Data) -> R) -> R {
    guard let base = line.baseAddress, !line.isEmpty else { return body(Data()) }
    return body(Data(bytesNoCopy: UnsafeMutableRawPointer(mutating: base), count: line.count, deallocator: .none))
}
