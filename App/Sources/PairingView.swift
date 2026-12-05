import OmiCaptureKit
import SwiftUI
import UIKit

/// Takes the pairing JSON the owner copies on his Mac (README, "Pairing"). The token stays in this
/// sheet and the Keychain; it is never shown back.
struct PairingView: View {
    let engine: CaptureEngine
    @Environment(\.dismiss) private var dismiss
    @State private var text = ""
    @State private var error: String?

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Button("Paste from clipboard") {
                        text = UIPasteboard.general.string ?? ""
                        error = nil
                    }
                    TextEditor(text: $text)
                        .font(.footnote.monospaced())
                        .frame(minHeight: 160)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                } footer: {
                    Text("One JSON object with url, public_key, device_token and the Cloudflare Access token.")
                }
                if let error {
                    Section { Text(error).foregroundStyle(.red) }
                }
            }
            .navigationTitle("Pair with the server")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
                        do {
                            try engine.pair(json: Data(text.utf8))
                            text = ""
                            dismiss()
                        } catch {
                            self.error = error.localizedDescription
                        }
                    }
                    .disabled(text.isEmpty)
                }
            }
        }
    }
}
