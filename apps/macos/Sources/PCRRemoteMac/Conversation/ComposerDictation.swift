import AVFoundation
import Foundation
import Speech

@MainActor
final class ComposerDictation {
    struct Target: Equatable {
        let context: String
        let scope: String
        let session: String
    }

    enum Failure: Error {
        case microphonePermission, speechPermission, microphoneBusy, microphoneUnavailable, languageUnavailable

        func message(_ l: AppLanguage) -> String {
            switch self {
            case .microphonePermission:
                l.text("请在“系统设置 → 隐私与安全性 → 麦克风”允许 Parallel Codex 使用麦克风，然后再点一次听写。", "Allow Parallel Codex in System Settings → Privacy & Security → Microphone, then start dictation again.")
            case .speechPermission:
                l.text("请在“系统设置 → 隐私与安全性 → 语音识别”允许 Parallel Codex 使用语音识别。", "Allow Parallel Codex in System Settings → Privacy & Security → Speech Recognition.")
            case .microphoneBusy:
                l.text("另一个输入框正在听写，请先结束那里的录音。", "Finish dictation in the other composer first.")
            case .microphoneUnavailable:
                l.text("无法录音。请在系统声音设置中检查输入设备后重试。", "Couldn’t record. Check the input device in Sound settings and try again.")
            case .languageUnavailable:
                l.text("此 Mac 当前无法识别所选语言，请检查系统听写语言。", "Speech recognition is unavailable for this language. Check your Mac’s dictation languages.")
            }
        }
    }

    typealias Capture = @MainActor (URL, @escaping @MainActor () -> Void) throws -> () -> Void
    typealias Transcribe = (URL, AppLanguage, @escaping @MainActor () -> Void) async throws -> String?
    private let requestAccess: () async -> Bool
    private let capture: Capture
    private let transcribe: Transcribe
    private static weak var microphoneOwner: ComposerDictation?
    private(set) var target: Target?
    private var directory: URL?
    private var stopCapture: (() -> Void)?
    private var recognition: Task<String?, Error>?

    init(requestAccess: @escaping () async -> Bool = { await AVCaptureDevice.requestAccess(for: .audio) },
         capture: @escaping Capture = MicrophoneCapture.begin,
         transcribe: @escaping Transcribe = ComposerSpeechRecognition.text) {
        self.requestAccess = requestAccess
        self.capture = capture
        self.transcribe = transcribe
    }

    func start(_ target: Target, captureEnded: @escaping @MainActor () -> Void) -> Task<Void, Error> {
        guard self.target == nil, Self.microphoneOwner == nil else { return Task { throw Failure.microphoneBusy } }
        // Reserve synchronously so a quick second click can cancel before the privacy prompt returns.
        self.target = target
        Self.microphoneOwner = self
        return Task {
            do {
                guard self.target == target else { throw CancellationError() }
                let allowed = await requestAccess()
                guard self.target == target else { throw CancellationError() }
                guard allowed else { throw Failure.microphonePermission }
                let folder = FileManager.default.temporaryDirectory.appendingPathComponent("pcr-voice-" + UUID().uuidString, isDirectory: true)
                try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
                directory = folder
                stopCapture = try capture(folder.appendingPathComponent("speech.wav"), captureEnded)
            } catch {
                if self.target == target { cancel() }
                throw error
            }
        }
    }

    func finish(_ target: Target, language: AppLanguage, preparingLanguage: @escaping @MainActor () -> Void) async throws -> String? {
        guard self.target == target, let stopCapture, let directory, recognition == nil else { throw CancellationError() }
        self.stopCapture = nil
        stopCapture()
        if Self.microphoneOwner === self { Self.microphoneOwner = nil }
        let task = Task { try await transcribe(directory.appendingPathComponent("speech.wav"), language, preparingLanguage) }
        recognition = task
        defer { if self.target == target { cancel() } }
        let result: String?
        do {
            result = try await task.value
        } catch let error as NSError where error.domain == "kAFAssistantErrorDomain" && error.code == 1110 {
            // SFSpeechRecognitionTask uses this code when it cannot recognize any speech.
            result = ""
        }
        guard self.target == target else { throw CancellationError() }
        return result?.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    func cancel() {
        target = nil
        stopCapture?()
        stopCapture = nil
        if Self.microphoneOwner === self { Self.microphoneOwner = nil }
        recognition?.cancel()
        recognition = nil
        if let directory { try? FileManager.default.removeItem(at: directory) }
        directory = nil
    }
}

@MainActor
final class MicrophoneCapture: NSObject, AVAudioRecorderDelegate {
    private let recorder: AVAudioRecorder
    private var ended: (@MainActor () -> Void)?

    private init(url: URL, ended: @escaping @MainActor () -> Void) throws {
        recorder = try AVAudioRecorder(url: url, settings: [
            AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: 16_000,
            AVNumberOfChannelsKey: 1, AVLinearPCMBitDepthKey: 16
        ])
        self.ended = ended
        super.init()
        recorder.delegate = self
    }

    static func begin(_ url: URL, ended: @escaping @MainActor () -> Void) throws -> () -> Void {
        let capture = try MicrophoneCapture(url: url, ended: ended)
        guard capture.recorder.record() else { throw ComposerDictation.Failure.microphoneUnavailable }
        return {
            capture.ended = nil
            capture.recorder.stop()
        }
    }

    nonisolated func audioRecorderDidFinishRecording(_ recorder: AVAudioRecorder, successfully flag: Bool) {
        Task { @MainActor in ended?() }
    }

    nonisolated func audioRecorderEncodeErrorDidOccur(_ recorder: AVAudioRecorder, error: Error?) {
        Task { @MainActor in ended?() }
    }
}

enum ComposerSpeechRecognition {
    static func text(_ url: URL, language: AppLanguage, preparingLanguage: @escaping @MainActor () -> Void) async throws -> String? {
        let audio = try AVAudioFile(forReading: url, commonFormat: .pcmFormatFloat32, interleaved: false)
        guard audio.length > 0 else { return nil }
        guard try containsAudioSignal(audio) else { return "" }
        let locale = Locale(identifier: language == .chinese ? "zh-CN" : "en-US")
        #if compiler(>=6.2)
        if #available(macOS 26, *), SpeechTranscriber.isAvailable,
           let supported = await SpeechTranscriber.supportedLocale(equivalentTo: locale) {
            let transcriber = SpeechTranscriber(locale: supported, preset: .transcription)
            if let install = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
                await preparingLanguage()
                try await install.downloadAndInstall()
            }
            try Task.checkCancellation()
            let analyzer = SpeechAnalyzer(modules: [transcriber])
            let results = transcriber.results
            return try await withTaskCancellationHandler {
                try await analyzer.start(inputAudioFile: audio, finishAfterFile: true)
                var text = ""
                for try await result in results { text += String(result.text.characters) }
                try Task.checkCancellation()
                return text
            } onCancel: {
                Task { await analyzer.cancelAndFinishNow() }
            }
        }
        #endif
        return try await legacyText(url, locale: locale)
    }

    // Some recognizers invent words for digital silence. Any nonzero sample, even a whisper, goes through.
    private static func containsAudioSignal(_ audio: AVAudioFile) throws -> Bool {
        guard let buffer = AVAudioPCMBuffer(pcmFormat: audio.processingFormat, frameCapacity: 4096),
              let channels = buffer.floatChannelData else { throw CocoaError(.fileReadCorruptFile) }
        defer { audio.framePosition = 0 }
        while audio.framePosition < audio.length {
            try Task.checkCancellation()
            try audio.read(into: buffer)
            guard buffer.frameLength > 0 else { break }
            for channel in 0..<Int(buffer.format.channelCount) {
                let samples = UnsafeBufferPointer(start: channels[channel], count: Int(buffer.frameLength))
                if samples.contains(where: { $0 != 0 }) { return true }
            }
        }
        return false
    }

    private static func legacyText(_ url: URL, locale: Locale) async throws -> String {
        let authorized = await withCheckedContinuation { continuation in
            SFSpeechRecognizer.requestAuthorization { continuation.resume(returning: $0 == .authorized) }
        }
        try Task.checkCancellation()
        guard authorized else { throw ComposerDictation.Failure.speechPermission }
        guard let recognizer = SFSpeechRecognizer(locale: locale), recognizer.isAvailable else {
            throw ComposerDictation.Failure.languageUnavailable
        }
        let request = SFSpeechURLRecognitionRequest(url: url)
        request.requiresOnDeviceRecognition = recognizer.supportsOnDeviceRecognition
        request.shouldReportPartialResults = false
        request.addsPunctuation = true
        let (results, output) = AsyncThrowingStream.makeStream(of: String.self)
        let task = recognizer.recognitionTask(with: request) { result, error in
            if let result, result.isFinal {
                output.yield(result.bestTranscription.formattedString)
                output.finish()
            } else if let error { output.finish(throwing: error) }
        }
        defer { task.cancel() }
        for try await text in results { return text }
        try Task.checkCancellation()
        return ""
    }
}
