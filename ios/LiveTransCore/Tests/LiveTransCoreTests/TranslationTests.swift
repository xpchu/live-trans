import Foundation
import Testing
@testable import LiveTransCore

@Test func promptNamesTheTarget() {
    let prompt = systemPrompt(target: "Simplified Chinese")
    #expect(prompt.hasPrefix("You translate live speech transcripts into Simplified Chinese"))
    #expect(prompt.hasSuffix("output exactly … and nothing else."))
}

@Test func cacheMarkerIsOnTheNewestFinishedTranslation() throws {
    let messages = ClaudeService.messages(text: "new", history: [
        HistoryItem(source: "a", translation: "A"), HistoryItem(source: "b", translation: "B"),
    ])
    #expect(messages.count == 5)
    #expect(messages[1]["content"] as? String == "A")
    let block = try #require((messages[3]["content"] as? [[String: Any]])?.first)
    #expect(block["text"] as? String == "B")
    #expect(block["cache_control"] != nil)
    #expect(messages[4]["content"] as? String == "<transcript>\nnew\n</transcript>")
    #expect(ClaudeService.messages(text: "new", history: []).count == 1)
}

@Test func thinkingIsTurnedOffAsFarAsTheModelAllows() {
    let model = ClaudeService.describe([
        "id": "m", "display_name": "M",
        "capabilities": [
            "effort": ["low": ["supported": false], "medium": ["supported": true], "high": ["supported": true]],
            "thinking": ["types": ["disabled": ["supported": false], "between_tools": ["supported": true]]],
        ],
    ])
    let fields = ClaudeService.thinkingFields(model, choice: thinkingOffChoice)
    #expect((fields["thinking"] as? [String: String])?["type"] == "between_tools")
    #expect((fields["output_config"] as? [String: String])?["effort"] == "medium")
    #expect(ClaudeService.thinkingFields(ModelInfo(id: "plain", name: "plain"), choice: "high").isEmpty)
}

@Test func theChosenEffortIsUsedOrTheNearestTheModelHas() {
    let model = ClaudeService.describe([
        "id": "m",
        "capabilities": [
            "effort": ["low": ["supported": true], "high": ["supported": true]],
            "thinking": ["types": ["adaptive": ["supported": true]]],
        ],
    ])
    #expect(model.efforts == ["low", "high"])
    let high = ClaudeService.thinkingFields(model, choice: "high")
    #expect((high["thinking"] as? [String: String])?["type"] == "adaptive")
    #expect((high["output_config"] as? [String: String])?["effort"] == "high")
    // This model can't turn thinking off, so "off" means its lowest level.
    let off = ClaudeService.thinkingFields(model, choice: thinkingOffChoice)
    #expect((off["output_config"] as? [String: String])?["effort"] == "low")
    #expect((ClaudeService.thinkingFields(model, choice: "max")["output_config"] as? [String: String])?["effort"] == "low")
}

@Test func compatibleServicesGetTheChosenEffort() throws {
    let service = { (thinking: String, url: String) in
        try OpenAICompatibleService(key: "", model: "m", baseURL: url, thinking: thinking)
    }
    #expect(try service("high", "https://example.com/v1").reasoningFields()["reasoning_effort"] as? String == "high")
    #expect(try service(thinkingOffChoice, "https://example.com/v1").reasoningFields()["reasoning_effort"] as? String == "none")
    #expect(try service(serviceDefaultChoice, "https://example.com/v1").reasoningFields().isEmpty)
    #expect(try service(thinkingOffChoice, "https://api.deepseek.com").reasoningFields()["thinking"] != nil)
    #expect(try service("high", "https://api.deepseek.com").reasoningFields()["reasoning_effort"] as? String == "high")
}

@Test func onlyTextAfterTheLastFallbackCounts() throws {
    let reply: [String: Any] = ["content": [
        ["type": "text", "text": "discarded"], ["type": "fallback"], ["type": "thinking", "thinking": "hm"],
        ["type": "text", "text": " 第一句\n\n 第二句 "],
    ]]
    #expect(try ClaudeService.extractText(reply) == "第一句\n第二句")
    #expect(throws: TranslationError.refused) { try ClaudeService.extractText(["stop_reason": "refusal"]) }
}

@Test func reasoningIsRemovedFromCompatibleServiceReplies() {
    #expect(OpenAICompatibleService.cleaned("<think>why\nnot</think>\n你好") == "你好")
    #expect(OpenAICompatibleService.cleaned("<think>never closed") == "")
}

@Test func claudeNeedsAKeyAndAModel() async {
    await #expect(throws: TranslationError.notConfigured) {
        try await ClaudeService(key: "", model: "m").translate(system: "", text: "", history: [], final: true)
    }
    await #expect(throws: TranslationError.notConfigured) {
        try await ClaudeService(key: "k", model: "").translate(system: "", text: "", history: [], final: true)
    }
}

@Test func theNewestHaikuIsTheDefaultModel() {
    let models = [ModelInfo(id: "claude-big", name: ""), ModelInfo(id: "claude-haiku-2", name: ""), ModelInfo(id: "claude-haiku-1", name: "")]
    #expect(defaultModel(models) == "claude-haiku-2")
    #expect(defaultModel([models[0]]) == "claude-big")
    #expect(defaultModel([]) == nil)
}

private actor FakeService: TranslationService {
    var requests: [(text: String, history: [HistoryItem], final: Bool)] = []
    var failuresLeft: Int
    let delay: Duration
    init(failures: Int = 0, delay: Duration = .zero) {
        failuresLeft = failures
        self.delay = delay
    }
    nonisolated func listModels() async throws -> [ModelInfo] { [] }
    func translate(system: String, text: String, history: [HistoryItem], final: Bool) async throws -> String {
        requests.append((text, history, final))
        try await Task.sleep(for: delay)
        if failuresLeft > 0 {
            failuresLeft -= 1
            throw TranslationError.service("busy")
        }
        return "[\(text)]"
    }
}

private actor Events {
    var all: [Translator.Event] = []
    func add(_ event: Translator.Event) { all.append(event) }
}

@Test func finishedSentencesAreTranslatedInOrderWithHistory() async throws {
    let service = FakeService()
    let events = Events()
    let translator = Translator(service: service, target: "Chinese") { await events.add($0) }
    let id = UUID()
    await translator.submit(id: id, text: "one")
    await translator.finish()
    await translator.submit(id: UUID(), text: "two")
    await translator.finish()
    let requests = await service.requests
    #expect(requests.map(\.text) == ["one", "two"])
    #expect(requests[1].history == [HistoryItem(source: "one", translation: "[one]")])
    guard case .final(let ids, let translation) = await events.all[0] else { Issue.record("no result"); return }
    #expect(ids == [id] && translation == "[one]")
}

@Test func aTranslatorContinuesFromTheHistoryItIsGiven() async throws {
    let service = FakeService()
    let earlier = [HistoryItem(source: "before", translation: "[before]")]
    let translator = Translator(service: service, target: "Chinese", history: earlier) { _ in }
    await translator.submit(id: UUID(), text: "next")
    await translator.finish()
    let requests = await service.requests
    #expect(requests[0].history == earlier)
}

@Test func aBacklogIsMergedIntoOneRequest() async throws {
    let service = FakeService(delay: .milliseconds(100))
    let events = Events()
    let translator = Translator(service: service, target: "Chinese") { await events.add($0) }
    await translator.submit(id: UUID(), text: "one")
    try await Task.sleep(for: .milliseconds(30))
    let second = UUID(), third = UUID()
    await translator.submit(id: second, text: "two")
    await translator.submit(id: third, text: "three")
    await translator.finish()
    #expect(await service.requests.map(\.text) == ["one", "two three"])
    guard case .final(let ids, _) = await events.all[1] else { Issue.record("no result"); return }
    #expect(ids == [second, third])
}

@Test func aBusyServiceIsRetriedForFinalsOnly() async throws {
    let service = FakeService(failures: 1)
    let events = Events()
    let translator = Translator(service: service, target: "Chinese") { await events.add($0) }
    await translator.submit(id: UUID(), text: "one")
    await translator.finish()
    #expect(await service.requests.count == 2)
    guard case .final = await events.all[0] else { Issue.record("no result"); return }
}

@Test func shortPartialsAreNotSentAndFinalsCancelPartials() async throws {
    let service = FakeService(delay: .milliseconds(200))
    let events = Events()
    let translator = Translator(service: service, target: "Chinese") { await events.add($0) }
    await translator.updatePartial("hi")
    try await Task.sleep(for: .milliseconds(20))
    #expect(await service.requests.isEmpty)
    await translator.updatePartial("a long enough partial")
    try await Task.sleep(for: .milliseconds(20))
    await translator.submit(id: UUID(), text: "done")
    await translator.finish()
    let all = await events.all
    #expect(all.count == 1)
    guard case .final = all[0] else { Issue.record("partial shown after final"); return }
}
