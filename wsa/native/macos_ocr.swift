import AppKit
import Foundation
import Vision

if ![2, 3, 5].contains(CommandLine.arguments.count) {
    fputs("usage: macos_ocr IMAGE_PATH\n", stderr)
    exit(64)
}

let imageURL = URL(fileURLWithPath: CommandLine.arguments[1])
guard let image = NSImage(contentsOf: imageURL),
      let tiff = image.tiffRepresentation,
      let bitmap = NSBitmapImageRep(data: tiff),
      let cgImage = bitmap.cgImage else {
    fputs("failed to load image\n", stderr)
    exit(65)
}

let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.usesLanguageCorrection = true
request.recognitionLanguages = ["zh-Hans", "zh-Hant", "en-US"]

// Crop pixels before Vision sees them. Project normalized coordinates back to the window.
let width = CGFloat(cgImage.width)
let height = CGFloat(cgImage.height)
var area = CGRect(x: 0, y: 0, width: width, height: height)
let args = CommandLine.arguments
if args.count == 3 && args[2] == "header" {
    area.size.height = ceil(height * 0.065)
} else if args.count == 5 && args[2] == "body",
          let x = Double(args[3]), x >= 0.16 && x <= 0.46 {
    area = CGRect(x: width * CGFloat(x), y: height * 0.06,
                  width: width * (1 - CGFloat(x)), height: height * 0.825).integral
} else if args.count != 2 {
    exit(64)
}
guard let cropped = cgImage.cropping(to: area) else { exit(65) }
if args.count == 5 && args[4] == "retain" {
    guard let png = NSBitmapImageRep(cgImage: cropped).representation(using: .png, properties: [:])
    else { exit(65) }
    do { try png.write(to: imageURL, options: .atomic) } catch { exit(65) }
}
let handler = VNImageRequestHandler(cgImage: cropped, options: [:])
do {
    try handler.perform([request])
} catch {
    fputs("vision ocr failed: \(error)\n", stderr)
    exit(66)
}

struct BoundingBox: Encodable {
    let x: Double
    let y: Double
    let width: Double
    let height: Double
}

struct OCRObservation: Encodable {
    let text: String
    let confidence: Float
    let bbox: BoundingBox
    let source: String
}

let observations = (request.results ?? [])
    .compactMap { observation -> OCRObservation? in
        guard let candidate = observation.topCandidates(1).first else {
            return nil
        }
        let text = candidate.string.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.isEmpty {
            return nil
        }
        let box = observation.boundingBox
        return OCRObservation(
            text: text,
            confidence: observation.confidence,
            bbox: BoundingBox(
                x: Double((area.minX + box.origin.x * area.width) / width),
                y: Double((height - area.maxY + box.origin.y * area.height) / height),
                width: Double(box.size.width * area.width / width),
                height: Double(box.size.height * area.height / height)
            ),
            source: "vision"
        )
    }
    .sorted { left, right in
        let leftMidY = left.bbox.y + left.bbox.height / 2
        let rightMidY = right.bbox.y + right.bbox.height / 2
        let yDelta = abs(leftMidY - rightMidY)
        if yDelta > 0.01 {
            return leftMidY > rightMidY
        }
        return left.bbox.x < right.bbox.x
    }

let encoder = JSONEncoder()
for observation in observations {
    guard let data = try? encoder.encode(observation),
          let line = String(data: data, encoding: .utf8) else {
        continue
    }
    print(line)
}
