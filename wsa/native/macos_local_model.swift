import Foundation
import FoundationModels

// No tools, cloud model, conversation history or filesystem access.
@main
struct LocalDraft {
    static func main() async {
        guard #available(macOS 26.0, *) else { print("unsupported_os"); return }
        let model = SystemLanguageModel.default
        switch model.availability {
        case .available: break
        case .unavailable(let reason):
            switch reason {
            case .appleIntelligenceNotEnabled: print("not_enabled")
            case .modelNotReady: print("not_ready")
            case .deviceNotEligible: print("not_eligible")
            @unknown default: print("unavailable")
            }
            return
        }
        if CommandLine.arguments.contains("--status") { print("ready"); return }
        guard let line = readLine(), let data = line.data(using: .utf8),
              let input = try? JSONDecoder().decode([String:String].self, from: data),
              let instructions = input["instructions"], let prompt = input["prompt"] else {
            print("invalid_input")
            return
        }
        do {
            let session = LanguageModelSession(model: model, tools: [], instructions: instructions)
            let response = try await session.respond(to: prompt, options: GenerationOptions(maximumResponseTokens: 192))
            let encoded = try JSONEncoder().encode(["text": response.content])
            print(String(decoding: encoded, as: UTF8.self))
        } catch {
            print("generation_failed")
        }
    }
}
