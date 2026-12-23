import Foundation
import SQLite3

public enum SQLiteValue: Equatable, Sendable {
    case null
    case int(Int64)
    case real(Double)
    case text(String)
    case blob(Data)

    public var int: Int64? {
        switch self {
        case .int(let value): return value
        case .real(let value): return Int64(value)
        default: return nil
        }
    }

    public var double: Double? {
        switch self {
        case .int(let value): return Double(value)
        case .real(let value): return value
        default: return nil
        }
    }

    public var string: String? {
        if case .text(let value) = self { return value }
        return nil
    }

    /// Numeric columns are epoch seconds or milliseconds; text columns are parsed as dates.
    public var date: Date? {
        switch self {
        case .int(let value): return DateParsing.epoch(value)
        case .real(let value): return Date(timeIntervalSince1970: value)
        case .text(let text): return DateParsing.parse(text)
        default: return nil
        }
    }
}

public enum SQLiteError: Error, CustomStringConvertible {
    case open(String)
    case query(String)

    public var description: String {
        switch self {
        case .open(let message): return "无法打开数据库：\(message)"
        case .query(let message): return "查询失败：\(message)"
        }
    }
}

/// Read-only connection to another app's SQLite database.
///
/// These databases are usually in WAL mode and owned by a running app. When neither `-shm` nor a
/// non-empty `-wal` file is present, the reader opens directly with `immutable=1` in a single shot
/// to avoid redundant locking probes. Otherwise it tries a normal read-only open (sees the latest
/// WAL content), a private copy with its WAL (when the app left a non-empty log behind and a
/// read-only open cannot replay it), `immutable=1`, and finally a private copy again.
/// It never writes to the original files.
public final class SQLiteReader {
    private var db: OpaquePointer?
    private let temporaryCopy: URL?

    public static func open(_ path: String) throws -> SQLiteReader {
        let encoded = uriEncode(path)
        let hasSHM = FileManager.default.fileExists(atPath: path + "-shm")
        let hasWAL = hasContent(path + "-wal")

        if !hasSHM && !hasWAL {
            if let reader = try? SQLiteReader(uri: "file:\(encoded)?immutable=1", temporaryCopy: nil) {
                return reader
            }
            if let reader = try? SQLiteReader(uri: "file:\(encoded)?mode=ro", temporaryCopy: nil) {
                return reader
            }
            return try copied(path)
        }

        if let reader = try? SQLiteReader(uri: "file:\(encoded)?mode=ro", temporaryCopy: nil) {
            return reader
        }
        // A read-only open cannot recover a write-ahead log. When the app left a non-empty one
        // behind (after a crash, say), `immutable=1` would read the database without its latest
        // writes, so the two files are copied and the copy is brought up to date instead.
        if hasWAL, let reader = try? copied(path) {
            return reader
        }
        if let reader = try? SQLiteReader(uri: "file:\(encoded)?immutable=1", temporaryCopy: nil) {
            return reader
        }
        return try copied(path)
    }

    private static func hasContent(_ path: String) -> Bool {
        var st = stat()
        guard stat(path, &st) == 0 else { return false }
        return st.st_size > 0
    }

    /// Copies the database and its write-ahead log, then opens the copy for writing so SQLite can
    /// replay the log into it. Only the copy is ever written to; it is deleted when the reader goes away.
    private static func copied(_ path: String) throws -> SQLiteReader {
        let copy = FileManager.default.temporaryDirectory
            .appendingPathComponent("agenthub-\(UUID().uuidString).sqlite")
        do {
            try FileManager.default.copyItem(atPath: path, toPath: copy.path)
            // The shared-memory file is left behind on purpose: a stale one is what a read-only open
            // cannot get past, and SQLite rebuilds it for the copy.
            if FileManager.default.fileExists(atPath: path + "-wal") {
                try FileManager.default.copyItem(atPath: path + "-wal", toPath: copy.path + "-wal")
            }
            return try SQLiteReader(uri: "file:\(uriEncode(copy.path))", temporaryCopy: copy, readOnly: false)
        } catch {
            removeCopy(copy)
            throw error
        }
    }

    private static func removeCopy(_ url: URL) {
        for suffix in ["", "-wal", "-shm", "-journal"] {
            try? FileManager.default.removeItem(atPath: url.path + suffix)
        }
    }

    private static func uriEncode(_ path: String) -> String {
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: "/-._~")
        return path.addingPercentEncoding(withAllowedCharacters: allowed) ?? path
    }

    private init(uri: String, temporaryCopy: URL?, readOnly: Bool = true) throws {
        var handle: OpaquePointer?
        let options: Int32 = readOnly ? SQLITE_OPEN_READONLY : SQLITE_OPEN_READWRITE
        let code = sqlite3_open_v2(uri, &handle, options | SQLITE_OPEN_URI, nil)
        guard code == SQLITE_OK, let handle else {
            let message = handle.map { String(cString: sqlite3_errmsg($0)) } ?? "code \(code)"
            sqlite3_close(handle)
            throw SQLiteError.open(message)
        }
        sqlite3_busy_timeout(handle, 1500)
        db = handle
        self.temporaryCopy = temporaryCopy

        // An open handle can still be unusable, so verify with an O(1) probe before handing it out.
        do {
            try queryRows("select 1 from sqlite_master limit 1") { _ in }
        } catch {
            sqlite3_close(handle)
            db = nil
            throw error
        }
    }

    deinit {
        if let db { sqlite3_close(db) }
        if let temporaryCopy { Self.removeCopy(temporaryCopy) }
    }

    /// Streams rows without allocating per-row `[String: SQLiteValue]` dictionaries.
    /// The statement pointer passed to `visitor` is only valid during that callback invocation.
    public func queryRows(_ sql: String, _ visitor: (OpaquePointer) -> Void) throws {
        guard let db else { throw SQLiteError.query("database closed") }
        var statement: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &statement, nil) == SQLITE_OK, let statement else {
            throw SQLiteError.query(String(cString: sqlite3_errmsg(db)))
        }
        defer { sqlite3_finalize(statement) }

        while true {
            let code = sqlite3_step(statement)
            if code == SQLITE_ROW {
                visitor(statement)
            } else if code == SQLITE_DONE {
                return
            } else {
                throw SQLiteError.query(String(cString: sqlite3_errmsg(db)))
            }
        }
    }

    public func query(_ sql: String) throws -> [[String: SQLiteValue]] {
        var rows: [[String: SQLiteValue]] = []
        var names: [String]?
        try queryRows(sql) { statement in
            let columnCount = Int(sqlite3_column_count(statement))
            let columnNames: [String]
            if let existing = names {
                columnNames = existing
            } else {
                columnNames = (0..<columnCount).map { String(cString: sqlite3_column_name(statement, Int32($0))) }
                names = columnNames
            }
            var row: [String: SQLiteValue] = Dictionary(minimumCapacity: columnCount)
            for idx in 0..<columnCount {
                let col = Int32(idx)
                let name = columnNames[idx]
                switch sqlite3_column_type(statement, col) {
                case SQLITE_INTEGER:
                    row[name] = .int(sqlite3_column_int64(statement, col))
                case SQLITE_FLOAT:
                    row[name] = .real(sqlite3_column_double(statement, col))
                case SQLITE_TEXT:
                    if let ptr = sqlite3_column_text(statement, col) {
                        row[name] = .text(String(cString: ptr))
                    } else {
                        row[name] = .null
                    }
                case SQLITE_BLOB:
                    if let bytes = sqlite3_column_blob(statement, col) {
                        row[name] = .blob(Data(bytes: bytes, count: Int(sqlite3_column_bytes(statement, col))))
                    } else {
                        row[name] = .blob(Data())
                    }
                default:
                    row[name] = .null
                }
            }
            rows.append(row)
        }
        return rows
    }

    @inline(__always)
    public static func columnString(_ stmt: OpaquePointer, _ index: Int32) -> String? {
        guard sqlite3_column_type(stmt, index) == SQLITE_TEXT,
              let ptr = sqlite3_column_text(stmt, index) else { return nil }
        return String(cString: ptr)
    }

    @inline(__always)
    public static func columnInt(_ stmt: OpaquePointer, _ index: Int32) -> Int64? {
        switch sqlite3_column_type(stmt, index) {
        case SQLITE_INTEGER: return sqlite3_column_int64(stmt, index)
        case SQLITE_FLOAT: return Int64(sqlite3_column_double(stmt, index))
        default: return nil
        }
    }

    @inline(__always)
    public static func columnDouble(_ stmt: OpaquePointer, _ index: Int32) -> Double? {
        switch sqlite3_column_type(stmt, index) {
        case SQLITE_INTEGER: return Double(sqlite3_column_int64(stmt, index))
        case SQLITE_FLOAT: return sqlite3_column_double(stmt, index)
        default: return nil
        }
    }

    @inline(__always)
    public static func columnDate(_ stmt: OpaquePointer, _ index: Int32) -> Date? {
        switch sqlite3_column_type(stmt, index) {
        case SQLITE_INTEGER: return DateParsing.epoch(sqlite3_column_int64(stmt, index))
        case SQLITE_FLOAT: return Date(timeIntervalSince1970: sqlite3_column_double(stmt, index))
        case SQLITE_TEXT:
            guard let ptr = sqlite3_column_text(stmt, index) else { return nil }
            return DateParsing.parse(String(cString: ptr))
        default: return nil
        }
    }

    /// Exposes a BLOB column as a zero-copy `Data` valid only during `body`.
    @inline(__always)
    public static func withColumnBlob<R>(_ stmt: OpaquePointer, _ index: Int32, _ body: (Data) -> R) -> R? {
        guard sqlite3_column_type(stmt, index) == SQLITE_BLOB,
              let bytes = sqlite3_column_blob(stmt, index) else { return nil }
        let len = Int(sqlite3_column_bytes(stmt, index))
        guard len > 0 else { return nil }
        let data = Data(bytesNoCopy: UnsafeMutableRawPointer(mutating: bytes), count: len, deallocator: .none)
        return body(data)
    }
}

extension Dictionary where Key == String, Value == SQLiteValue {
    func string(_ key: String) -> String? { self[key]?.string }
    func int(_ key: String) -> Int64? { self[key]?.int }
    func double(_ key: String) -> Double? { self[key]?.double }
    func date(_ key: String) -> Date? { self[key]?.date }
}

/// Status words that mean an agent turn has ended. Matched as substrings, because apps compose
/// them into longer codes such as `CASCADE_RUN_STATUS_IDLE`.
let terminalKeywords = ["idle", "complete", "abort", "fail", "cancel", "error", "stop", "done", "finish"]

func isActiveStatus(_ status: String?) -> Bool {
    let value = trimmed(status).lowercased()
    guard !value.isEmpty else { return false }
    return !terminalKeywords.contains { value.contains($0) }
}
