import SwiftUI

/// The app's colours: earthy and calm, light and dark. Moss for actions and checked sets, warm stone behind,
/// clay for problems.
enum Theme {
    static let moss = Color(light: 0x4F6B45, dark: 0x93B283)
    static let stone = Color(light: 0xF3EFE6, dark: 0x1B1A17)
    static let card = Color(light: 0xFBF9F4, dark: 0x282621)
    static let clay = Color(light: 0xB0603A, dark: 0xD9906B)
    static let bark = Color(light: 0x8A8172, dark: 0x9C9484)
}

extension Color {
    init(light: UInt32, dark: UInt32) {
        self.init(uiColor: UIColor { $0.userInterfaceStyle == .dark ? UIColor(hex: dark) : UIColor(hex: light) })
    }
}

private extension UIColor {
    convenience init(hex: UInt32) {
        self.init(red: CGFloat(hex >> 16 & 0xFF) / 255, green: CGFloat(hex >> 8 & 0xFF) / 255,
                  blue: CGFloat(hex & 0xFF) / 255, alpha: 1)
    }
}
