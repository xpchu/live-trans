import XCTest

/// Really touches the app: the session drawer has to follow a finger, not just a button.
final class DrawerTests: XCTestCase {
    private var app: XCUIApplication!

    override func setUp() {
        continueAfterFailure = false
        app = XCUIApplication()
        app.launchArguments += ["-AppleLanguages", "(en)", "-AppleLocale", "en_US"]
        app.launch()
    }

    private var drawerHeading: XCUIElement { app.staticTexts["Sessions"] }

    private func assertDrawer(open: Bool, file: StaticString = #filePath, line: UInt = #line) {
        let expected = NSPredicate(format: open ? "exists == true AND hittable == true" : "exists == false OR hittable == false")
        let result = XCTWaiter.wait(for: [expectation(for: expected, evaluatedWith: drawerHeading)], timeout: 3)
        XCTAssertEqual(result, .completed, "drawer should be \(open ? "open" : "closed")", file: file, line: line)
    }

    private func openWithButton() {
        app.navigationBars.buttons["Sessions"].tap()
        assertDrawer(open: true)
    }

    /// Drags between two points given as fractions of the screen.
    private func drag(from start: CGVector, to end: CGVector, seconds: TimeInterval = 0.1) {
        let window = app.windows.firstMatch
        window.coordinate(withNormalizedOffset: start)
            .press(forDuration: 0.01, thenDragTo: window.coordinate(withNormalizedOffset: end), withVelocity: .fast, thenHoldForDuration: 0)
    }

    func testButtonOpensAndTappingBesideItCloses() {
        openWithButton()
        app.windows.firstMatch.coordinate(withNormalizedOffset: CGVector(dx: 0.95, dy: 0.5)).tap()
        assertDrawer(open: false)
    }

    func testShortSwipeOnTheScreenBesideTheListCloses() {
        openWithButton()
        drag(from: CGVector(dx: 0.97, dy: 0.5), to: CGVector(dx: 0.84, dy: 0.5))
        assertDrawer(open: false)
    }

    func testLongSwipeOnTheScreenBesideTheListCloses() {
        openWithButton()
        drag(from: CGVector(dx: 0.95, dy: 0.5), to: CGVector(dx: 0.2, dy: 0.5))
        assertDrawer(open: false)
    }

    func testSwipingASessionShowsItsActionsAndKeepsTheDrawerOpen() {
        openWithButton()
        app.buttons["New Session"].firstMatch.waitForExistence(timeout: 2)
        let row = app.windows.firstMatch.coordinate(withNormalizedOffset: CGVector(dx: 0.4, dy: 0.14))
        row.press(forDuration: 0.01, thenDragTo: app.windows.firstMatch.coordinate(withNormalizedOffset: CGVector(dx: 0.1, dy: 0.14)),
                  withVelocity: .fast, thenHoldForDuration: 0.1)
        XCTAssertTrue(app.buttons["Delete"].waitForExistence(timeout: 3), "swiping a session should show Delete")
        assertDrawer(open: true)
    }

    func testSwipingFromTheEdgeOpens() {
        drag(from: CGVector(dx: 0.005, dy: 0.5), to: CGVector(dx: 0.5, dy: 0.5))
        assertDrawer(open: true)
    }

    func testVerticalSwipeLeavesItOpen() {
        openWithButton()
        drag(from: CGVector(dx: 0.4, dy: 0.6), to: CGVector(dx: 0.4, dy: 0.3))
        assertDrawer(open: true)
    }
}

/// Before the model is downloaded, Start asks first, in the middle of the screen.
final class DownloadPromptTests: XCTestCase {
    func testStartAsksBeforeDownloading() {
        let app = XCUIApplication()
        app.launchArguments += ["-AppleLanguages", "(en)", "-AppleLocale", "en_US", "-modelReady", "NO"]
        app.launch()
        app.buttons["Start Listening"].tap()
        let alert = app.alerts["Download the Speech Model?"]
        XCTAssertTrue(alert.waitForExistence(timeout: 3))
        let screen = app.windows.firstMatch.frame, box = alert.frame
        XCTAssertLessThan(abs(box.midX - screen.midX), 2, "the prompt should be centred")
        XCTAssertLessThan(abs(box.midY - screen.midY), screen.height * 0.15, "the prompt should be centred")
        let shot = XCTAttachment(screenshot: app.screenshot()); shot.lifetime = .keepAlways; add(shot)
        alert.buttons["Cancel"].tap()
        XCTAssertFalse(alert.waitForExistence(timeout: 1))
    }
}
