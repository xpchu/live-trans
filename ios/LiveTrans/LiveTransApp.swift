import SwiftUI

#if os(iOS)
@main
struct LiveTransApp: App {
    @State private var model = AppModel()

    var body: some Scene {
        WindowGroup {
            ContentView(model: model)
                .preferredColorScheme(.dark)
        }
    }
}
#endif

/// The interface follows the system's language: Chinese if it is set to Chinese, otherwise English.
func tr(_ chinese: String, _ english: String) -> String {
    Locale.preferredLanguages.first?.hasPrefix("zh") == true ? chinese : english
}
