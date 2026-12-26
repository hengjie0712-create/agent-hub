import Carbon.HIToolbox
import Foundation

/// System-wide hotkey registered through Carbon, which needs no Accessibility permission.
final class HotKey {
    /// Carbon modifier mask for Option (⌥).
    static let option: UInt32 = 0x800
    /// Carbon modifier mask for Shift (⇧).
    static let shift: UInt32 = 0x200
    /// Virtual key code for Space.
    static let space: UInt32 = 49

    private var handler: EventHandlerRef?
    private var registered: EventHotKeyRef?
    private let identifier = UInt32.random(in: 1...UInt32.max)
    private let onKeyDown: () -> Void

    init?(keyCode: UInt32, modifiers: UInt32, onKeyDown: @escaping () -> Void) {
        self.onKeyDown = onKeyDown

        var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        let context = Unmanaged.passUnretained(self).toOpaque()
        let installed = InstallEventHandler(GetApplicationEventTarget(), { _, event, context in
            guard let event, let context else { return OSStatus(eventNotHandledErr) }
            var pressed = EventHotKeyID()
            GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID), nil,
                              MemoryLayout<EventHotKeyID>.size, nil, &pressed)
            let hotKey = Unmanaged<HotKey>.fromOpaque(context).takeUnretainedValue()
            if pressed.id == hotKey.identifier { hotKey.onKeyDown() }
            return noErr
        }, 1, &spec, context, &handler)
        guard installed == noErr else { return nil }

        // 'AGHB' = Agent Hub.
        let added = RegisterEventHotKey(keyCode, modifiers, EventHotKeyID(signature: 0x41474842, id: identifier),
                                        GetApplicationEventTarget(), 0, &registered)
        guard added == noErr else { return nil }
    }

    deinit {
        if let registered { UnregisterEventHotKey(registered) }
        if let handler { RemoveEventHandler(handler) }
    }
}
