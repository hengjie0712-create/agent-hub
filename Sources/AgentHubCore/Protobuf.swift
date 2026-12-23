import Foundation

/// Minimal protobuf wire-format reader. It walks a message without a schema and hands back its
/// fields by number, which is enough to pull a few counters and timestamps out of Antigravity's
/// step metadata.
struct ProtobufFields {
    enum Value: Equatable {
        case varint(UInt64)
        case fixed64(UInt64)
        case fixed32(UInt32)
        case bytes(Data)

        /// The value as an integer when it is stored as a varint.
        var int: Int? {
            if case .varint(let number) = self { return number > UInt64(Int.max) ? Int.max : Int(number) }
            return nil
        }
    }

    let fields: [(number: Int, value: Value)]

    /// Nil when the data is not a well-formed message (or uses groups, which these files never do).
    init?(_ data: Data) {
        var cursor = Cursor(data)
        guard let fields = cursor.readFields() else { return nil }
        self.fields = fields
    }

    /// The length-delimited top-level fields with the given numbers. Everything else is skipped
    /// rather than copied, which matters for blobs that run to megabytes.
    static func messages(_ numbers: Set<Int>, in data: Data) -> [Int: [Data]]? {
        var cursor = Cursor(data)
        return cursor.extract(numbers)
    }

    func first(_ number: Int) -> Value? {
        fields.first { $0.number == number }?.value
    }

    /// Reads a message by offset into a zero-based `Data`, so bytes are only copied on request.
    private struct Cursor {
        let data: Data
        private var position = 0

        init(_ data: Data) {
            self.data = data.startIndex == 0 ? data : Data(data)
        }

        mutating func varint() -> UInt64? {
            var value: UInt64 = 0
            var shift: UInt64 = 0
            while position < data.count {
                let byte = data[position]
                position += 1
                value |= UInt64(byte & 0x7F) << shift
                if byte & 0x80 == 0 { return value }
                shift += 7
                if shift > 63 { return nil }
            }
            return nil
        }

        mutating func skip(_ length: Int) -> Bool {
            guard length >= 0, length <= data.count - position else { return false }
            position += length
            return true
        }

        mutating func slice(_ length: Int) -> Data? {
            guard skip(length) else { return nil }
            return data.subdata(in: (position - length)..<position)
        }

        mutating func tag() -> (number: Int, wire: UInt64)? {
            guard let key = varint(), key >> 3 > 0, key >> 3 < UInt64(Int.max) else { return nil }
            return (Int(key >> 3), key & 7)
        }

        /// Length of a length-delimited value, checked against what is actually left.
        mutating func length() -> Int? {
            guard let length = varint(), length < UInt64(Int.max), Int(length) <= data.count - position else { return nil }
            return Int(length)
        }

        mutating func readFields() -> [(number: Int, value: Value)]? {
            var fields: [(number: Int, value: Value)] = []
            while position < data.count {
                guard let (number, wire) = tag() else { return nil }
                switch wire {
                case 0:
                    guard let value = varint() else { return nil }
                    fields.append((number, .varint(value)))
                case 1:
                    guard let bytes = slice(8) else { return nil }
                    fields.append((number, .fixed64(bytes.withUnsafeBytes { $0.loadUnaligned(as: UInt64.self) })))
                case 2:
                    guard let length = length(), let bytes = slice(length) else { return nil }
                    fields.append((number, .bytes(bytes)))
                case 5:
                    guard let bytes = slice(4) else { return nil }
                    fields.append((number, .fixed32(bytes.withUnsafeBytes { $0.loadUnaligned(as: UInt32.self) })))
                default:
                    return nil
                }
            }
            return fields
        }

        mutating func extract(_ numbers: Set<Int>) -> [Int: [Data]]? {
            var found: [Int: [Data]] = [:]
            while position < data.count {
                guard let (number, wire) = tag() else { return nil }
                if wire == 2, numbers.contains(number) {
                    guard let length = length(), let bytes = slice(length) else { return nil }
                    found[number, default: []].append(bytes)
                } else if !skipValue(wire) {
                    return nil
                }
            }
            return found
        }

        /// Advances past a value of the given wire type.
        mutating func skipValue(_ wire: UInt64) -> Bool {
            switch wire {
            case 0: return varint() != nil
            case 1: return skip(8)
            case 2:
                guard let length = length() else { return false }
                return skip(length)
            case 5: return skip(4)
            default: return false
            }
        }
    }
}
