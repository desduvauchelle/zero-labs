import SwiftUI
import WebKit

struct WebContainer: NSViewRepresentable {
    let web: WebHost
    func makeNSView(context: Context) -> WKWebView { web.webView }
    func updateNSView(_ v: WKWebView, context: Context) {}
}

struct RootView: View {
    @ObservedObject var model: AppModel

    var body: some View {
        ZStack {
            if model.web.hasLoaded { WebContainer(web: model.web) }
            switch model.phase {
            case .checking, .starting:
                if !model.web.hasLoaded {
                    VStack(spacing: 12) { ProgressView(); Text("Starting \(model.paths.product.name)…").foregroundStyle(.secondary) }
                }
            case .setup:
                SetupView(setup: model.setup, product: model.paths.product, retry: model.retrySetup)
            case .running:
                EmptyView()
            case let .problem(title, message, tail):
                ProblemView(title: title, message: message, tail: tail, copy: model.problemText, action: ("Restart", model.restartServer))
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(nsColor: .windowBackgroundColor))
    }
}

struct StepIcon: View {
    let status: SetupModel.Status
    var body: some View {
        switch status {
        case .pending: Image(systemName: "circle").foregroundStyle(.secondary)
        case .running: ProgressView().controlSize(.small)
        case .done: Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
        case .failed: Image(systemName: "xmark.octagon.fill").foregroundStyle(.red)
        }
    }
}

func copyToPasteboard(_ s: String) {
    NSPasteboard.general.clearContents()
    NSPasteboard.general.setString(s, forType: .string)
}

struct LogBox: View {
    let lines: [String]
    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 1) {
                    ForEach(Array(lines.enumerated()), id: \.offset) { i, l in
                        Text(l).font(.system(size: 11, design: .monospaced)).foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading).id(i)
                    }
                }.padding(8)
            }
            .onChange(of: lines.count) { _, n in if n > 0 { proxy.scrollTo(n - 1, anchor: .bottom) } }
        }
        .background(Color.black.opacity(0.06), in: RoundedRectangle(cornerRadius: 8))
    }
}

struct SetupView: View {
    @ObservedObject var setup: SetupModel
    let product: Product
    let retry: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Setting up \(product.name)").font(.largeTitle.bold())
            Text("Installing the speech engine. This happens once and needs an internet connection, about 1 GB.")
                .foregroundStyle(.secondary)
            VStack(alignment: .leading, spacing: 10) {
                ForEach(setup.steps) { s in
                    HStack(spacing: 10) {
                        StepIcon(status: s.status).frame(width: 18)
                        Text(s.title).fontWeight(s.status == .running ? .semibold : .regular)
                    }
                }
            }
            if let f = setup.failure {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Failed: \(f.stepTitle)").font(.headline).foregroundStyle(.red)
                    Text(f.message).textSelection(.enabled)
                    Text("Last \(f.tail.count) log lines").font(.caption).foregroundStyle(.secondary)
                    LogBox(lines: f.tail)
                    HStack {
                        Button("Try again", action: retry).keyboardShortcut(.defaultAction)
                        Button("Copy details") { copyToPasteboard(setup.copyableDetails()) }
                    }
                }
            } else {
                LogBox(lines: Array(setup.log.suffix(200)))
            }
        }
        .padding(32)
        .frame(maxWidth: 760, maxHeight: .infinity, alignment: .topLeading)
    }
}

struct ProblemView: View {
    let title: String
    let message: String
    let tail: [String]
    let copy: String
    let action: (String, () -> Void)

    var body: some View {
        ZStack {
            Color.black.opacity(0.35)
            VStack(alignment: .leading, spacing: 12) {
                HStack(spacing: 8) {
                    Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                    Text(title).font(.title2.bold())
                }
                Text(message).textSelection(.enabled)
                if !tail.isEmpty {
                    Text("Last output").font(.caption).foregroundStyle(.secondary)
                    LogBox(lines: Array(tail.suffix(20))).frame(height: 220)
                }
                HStack {
                    Button(action.0, action: action.1).keyboardShortcut(.defaultAction)
                    Button("Copy details") { copyToPasteboard(copy) }
                }
            }
            .padding(24)
            .frame(maxWidth: 620)
            .background(Color(nsColor: .windowBackgroundColor), in: RoundedRectangle(cornerRadius: 14))
            .shadow(radius: 20)
        }
    }
}
