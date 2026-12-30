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
// Only inspect geometry across the whole window. Vision receives no pixels
// from the navigation rail, conversation list, search field or add button.
func detectInputTop(data: UnsafePointer<UInt8>, w: Int, h: Int, step: Int, left: Int, header: Int) -> Int? {
    let paneW = w - left
    guard paneW >= 200 else { return nil }
    let xs = Array(stride(from: left + 8, to: w - max(8, w / 50), by: max(1, paneW / 300)))
    guard !xs.isEmpty else { return nil }
    let minimum = xs.count * 4 / 5
    // Inset rules need two persistent side borders below the rounded corners.
    let inset = min(64, paneW / 6)
    func sideBorder(_ edge: Int, _ direction: Int, _ y: Int) -> Bool {
        for offset in 2..<inset {
            let x = edge + direction * offset
            if [12, 24, 36].allSatisfy({ dy in
                let p = (y + dy) * step + x
                return abs(Int(data[p]) - Int(data[p - direction])) >= 4
            }) { return true }
        }
        return false
    }
    let lo = header + 41, hi = h - 20
    guard lo < hi else { return nil }
    for y in lo..<hi {
        let l = y * step + left + inset, r = y * step + w - 1 - inset
        guard abs(Int(data[l]) - Int(data[l - step])) >= 4,
              abs(Int(data[r]) - Int(data[r - step])) >= 4 else { continue }
        var rowGrays: [Int] = []
        rowGrays.reserveCapacity(xs.count)
        var hits = 0
        for x in xs {
            let p = y * step + x
            let g = Int(data[p])
            rowGrays.append(g)
            if abs(g - Int(data[p - step])) >= 4 { hits += 1 }
        }
        if hits >= minimum {
            let sorted = rowGrays.sorted()
            let med = sorted[sorted.count / 2]
            var uniform = 0
            for g in rowGrays where abs(g - med) <= 6 { uniform += 1 }
            if uniform < minimum { continue }
            let a = y * step + left + 3, b = y * step + w - 4
            let flush = abs(Int(data[a]) - Int(data[a - step])) >= 4 &&
                        abs(Int(data[b]) - Int(data[b - step])) >= 4
            guard flush || (y + 36 < h && sideBorder(left, 1, y) && sideBorder(w - 1, -1, y)) else { continue }
            return y
        }
    }
    return nil
}

func detectHeaderBottom(data: UnsafePointer<UInt8>, w: Int, h: Int, step: Int, left: Int) -> Int {
    let paneW = w - left
    guard paneW >= 200 else { return 0 }
    let xs = Array(stride(from: left + 8, to: w - max(8, w / 50), by: max(1, paneW / 300)))
    guard !xs.isEmpty else { return 0 }
    let minimum = xs.count * 3 / 4
    var header = 0
    for y in max(24, h / 50)..<min(h / 4, 220) {
        let edge = y * step + left + 3
        guard abs(Int(data[edge]) - Int(data[edge - step])) >= 4 else { continue }
        var hits = 0
        for x in xs {
            let p = y * step + x
            if abs(Int(data[p]) - Int(data[p - step])) >= 4 { hits += 1 }
        }
        if hits >= minimum {
            if header != 0 && y - header > 5 { break }
            header = y
        }
    }
    return header
}

func chatPane(_ image: CGImage) -> (header: CGRect, inputTop: CGFloat)? {
    let w = image.width, h = image.height
    guard w >= 360, h >= 300, let ctx = CGContext(data: nil, width: w, height: h,
        bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceGray(),
        bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return nil }
    ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
    guard let data = ctx.data?.assumingMemoryBound(to: UInt8.self) else { return nil }
    let step = ctx.bytesPerRow
    let ys = Array(stride(from: h / 50, to: h - h / 50, by: max(1, h / 240)))
    guard !ys.isEmpty else { return nil }
    let required = ys.count * 3 / 4
    let minChatW = max(220, w / 5)
    let scanStart = max(16, w / 50)
    let scanEnd = w - minChatW
    var clusters: [(first: Int, last: Int)] = []
    if scanStart < scanEnd {
        for x in scanStart..<scanEnd {
            var hits = 0
            for y in ys {
                let p = y * step + x
                if abs(Int(data[p]) - Int(data[p - 1])) >= 2 { hits += 1 }
            }
            if hits >= required {
                if let last = clusters.last, x - last.last <= 8 {
                    clusters[clusters.count - 1].last = x
                } else {
                    clusters.append((x, x))
                }
            }
        }
    }
    let left: Int
    if clusters.count == 1 {
        left = clusters[0].last + 1
    } else if clusters.count == 2 {
        // Allow WeChat's standard 3-column layout (narrow left nav rail + session list + chat pane)
        // regardless of sidebar width ratio, while still rejecting unrelated multi-column windows.
        let navLimit = max(180, w * 22 / 100)
        guard clusters[0].last <= navLimit,
              clusters[1].first - clusters[0].last >= 60,
              w - (clusters[1].last + 1) >= minChatW else { return nil }
        left = clusters[1].last + 1
    } else if clusters.isEmpty {
        // Independent windows must pass the same edge checks as split windows.
        left = 0
    } else {
        return nil
    }
    let header = detectHeaderBottom(data: data, w: w, h: h, step: step, left: left)
    guard header > 0,
          let input = detectInputTop(data: data, w: w, h: h, step: step, left: left, header: header)
          else { return nil }
    return (CGRect(x: left, y: 0, width: w - left, height: header), CGFloat(input))
}

let bodyCrop = args.count == 3 && args[2] == "body-crop"
let pane = args.count == 2 || bodyCrop ? nil : chatPane(cgImage)
if args.count == 3 && args[2] == "header" {
    guard let panel = pane else { exit(0) }
    area = panel.header
} else if args.count == 5 && args[2] == "body",
          let x = Double(args[3]), x >= 0.0 && x <= 0.80, let panel = pane {
    let left = max(panel.header.minX, floor(width * CGFloat(x)))
    guard width - left >= 160 else { exit(64) }
    area = CGRect(x: left, y: panel.header.height, width: width-left,
                  height: panel.inputTop - panel.header.height)
    // Incremental requests can only shrink the independently validated chat pane.
    if args[4].hasPrefix("tail:") {
        guard let top = Int(args[4].dropFirst(5)), CGFloat(top) >= area.minY,
              CGFloat(top) < area.maxY - 32 else { exit(64) }
        area = CGRect(x: area.minX, y: CGFloat(top), width: area.width, height: area.maxY - CGFloat(top))
    }
} else if args.count != 2 && !bodyCrop {
    exit(64)
}
guard let cropped = cgImage.cropping(to: area) else { exit(65) }
if args.count == 5 && (args[4] == "retain" || args[4] == "crop") {
    guard let png = NSBitmapImageRep(cgImage: cropped).representation(using: .png, properties: [:])
    else { exit(65) }
    do { try png.write(to: imageURL, options: .atomic) } catch { exit(65) }
    if args[4] == "crop" { exit(0) }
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

if args.count == 3 && args[2] == "header" {
    let encoder = JSONEncoder()
    var titlePasses = Set<String>()
    func inspect(_ fraction: CGFloat, _ padding: CGFloat, _ label: String, zoom: Int = 1) throws {
        let roi = CGRect(x: 0, y: 0, width: floor(area.width*fraction), height: area.height)
        guard let part = cropped.cropping(to: roi) else { exit(65) }
        let canvasHeight = max(part.height, Int(ceil(roi.width * padding)))
        guard let ctx = CGContext(data: nil, width: part.width * zoom, height: canvasHeight * zoom,
            bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { exit(65) }
        ctx.scaleBy(x: CGFloat(zoom),y: CGFloat(zoom))
        ctx.interpolationQuality = .high
        ctx.setFillColor(CGColor(gray: 1, alpha: 1))
        ctx.fill(CGRect(x: 0,y: 0,width: part.width,height: canvasHeight))
        ctx.draw(part, in: CGRect(x: 0,y: canvasHeight-part.height,width: part.width,height: part.height))
        guard let image = ctx.makeImage() else { exit(65) }
        let scan = VNRecognizeTextRequest()
        scan.recognitionLevel = .accurate
        scan.usesLanguageCorrection = false
        scan.recognitionLanguages = ["zh-Hans","zh-Hant","en-US"]
        try VNImageRequestHandler(cgImage: image,options: [:]).perform([scan])
        for r in scan.results ?? [] {
            guard let text = r.topCandidates(1).first?.string else { continue }
            let b = r.boundingBox
            let box = BoundingBox(x: Double((area.minX+b.minX*roi.width)/width),
                y: Double(1-(1-b.minY)*CGFloat(canvasHeight)/height),
                width: Double(b.width*roi.width/width),height: Double(b.height*CGFloat(canvasHeight)/height))
            let titleMargin = min(area.width * 0.25, max(area.height * 2.2, 60))
            if b.minX * roi.width < titleMargin { titlePasses.insert(label) }
            let source = "right-" + label + "@" + String(Double(area.minX/width))
            let row = OCRObservation(text:text,confidence:r.confidence,bbox:box,source:source)
            print(String(decoding: try encoder.encode(row),as:UTF8.self))
        }
    }
    do {
        try inspect(1,0.25,"wide")
        try inspect(0.89,0.12,"title")
        try inspect(0.51,0.30,"focus")
        try inspect(0.27,0.4,"zoom",zoom:2)
        if titlePasses.count < 2 || titlePasses.isDisjoint(with: ["wide","title"]) {
            try inspect(1,0,"strip")
            try inspect(1,0.32,"widezoom",zoom:2)
            try inspect(0.42,0.38,"close")
        }
        exit(0)
    } catch { exit(66) }
}
// Re-read only the center of the approved body. No extra image is persisted.
func dateRows() -> [OCRObservation] {
    let strip = CGRect(x: area.width * 0.27, y: 0, width: area.width * 0.46, height: area.height).integral
    guard let tile = cropped.cropping(to: strip) else { return [] }
    let w = tile.width * 2, h = tile.height * 2
    guard w * h <= 24_000_000, let ctx = CGContext(data: nil, width: w, height: h,
        bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceGray(),
        bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return [] }
    ctx.interpolationQuality = .high
    ctx.draw(tile, in: CGRect(x: 0, y: 0, width: w, height: h))
    guard let pixels = ctx.data?.assumingMemoryBound(to: UInt8.self) else { return [] }
    let strideBytes = ctx.bytesPerRow
    var histogram = [Int](repeating: 0, count: 256)
    for y in stride(from: 0, to: h, by: 8) {
        for x in stride(from: 0, to: w, by: 8) { histogram[Int(pixels[y*strideBytes+x])] += 1 }
    }
    let background = histogram.indices.max { histogram[$0] < histogram[$1] } ?? 255
    let lut = (0...255).map { v -> UInt8 in
        let delta = background < 128 ? v - background : background - v
        return UInt8(clamping: 255 - delta * 3)
    }
    for y in 0..<h {
        let row = pixels.advanced(by: y * strideBytes)
        for x in 0..<w { row[x] = lut[Int(row[x])] }
    }
    guard let zoom = ctx.makeImage() else { return [] }
    let scan = VNRecognizeTextRequest()
    scan.recognitionLevel = .accurate
    scan.usesLanguageCorrection = false
    scan.recognitionLanguages = ["zh-Hans","zh-Hant","en-US"]
    do { try VNImageRequestHandler(cgImage: zoom, options: [:]).perform([scan]) }
    catch { return [] }
    return (scan.results ?? []).compactMap { hit -> OCRObservation? in
        guard let candidate = hit.topCandidates(1).first, candidate.confidence >= 0.5 else { return nil }
        let token = candidate.string.precomposedStringWithCompatibilityMapping.filter { !$0.isWhitespace }
        guard token.range(of: #"^(?:(?:今天|昨天|前天|(?:周|星期)[一二三四五六日天]|(?:\d{4}[年./-])?\d{1,2}[月./-]\d{1,2}日?(?:(?:周|星期)[一二三四五六日天])?)(?:(?:上午|下午|凌晨|中午|晚上)?\d{1,2}:\d{2}(?::\d{2})?)?|(?:上午|下午|凌晨|中午|晚上)?\d{1,2}:\d{2}(?::\d{2})?)$"#, options:.regularExpression) != nil else { return nil }
        let b = hit.boundingBox
        guard abs(b.midX - 0.5) < (candidate.confidence < 0.6 ? 0.04 : 0.09), b.height < 0.065, b.width < 0.95 else { return nil }
        return OCRObservation(text: token, confidence: candidate.confidence, bbox: BoundingBox(
            x: (area.minX + strip.minX + b.minX * strip.width) / width,
            y: (height - area.maxY + b.minY * strip.height) / height,
            width: b.width * strip.width / width, height: b.height * strip.height / height), source: "vision-date")
    }
}

// Re-read unusually wide, low-confidence short replies at a larger scale.
// Keep the original unless the new reading extends it and fits the box.
func refineShort(_ row: OCRObservation) -> OCRObservation {
    let b = row.bbox
    let bw = b.width * width, bh = b.height * height
    let original = row.text.filter { !$0.isWhitespace }
    guard row.confidence < 0.70, (1...8).contains(original.count), bh >= 16,
          bw < 300, bh < 90,
          original.range(of: #"^[\p{Han}]+$"#, options: .regularExpression) != nil else { return row }
    let short = original.count <= 3
    if short && bw / bh <= CGFloat(original.count) + 0.4 { return row }
    var votes: [String: Int] = [:]
    let x = b.x * width - area.minX, y = (1 - b.y - b.height) * height - area.minY
    let pad = (bh * (short ? 0.36 : 0.35)).rounded()
    let tight = CGRect(x: x.rounded(), y: y.rounded(), width: short ? ceil(bw) : bw.rounded(), height: bh.rounded())
        .insetBy(dx: -pad, dy: -pad)
    let expanded = CGRect(x: x, y: y, width: bw, height: bh)
        .insetBy(dx: -bh * 0.36, dy: -bh * 0.38).integral
    let compact = tight.insetBy(dx: 1, dy: 1)
    let margins = short ? [tight, compact, expanded] : [tight, compact, tight.insetBy(dx: -2, dy: -2)]
    for rect in margins {
        guard let part = cropped.cropping(to: rect),
              let ctx = CGContext(data: nil, width: part.width * 3, height: part.height * 3,
                  bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { continue }
        ctx.interpolationQuality = .high
        ctx.draw(part, in: CGRect(x: 0, y: 0, width: ctx.width, height: ctx.height))
        guard let image = ctx.makeImage() else { continue }
        let scan = VNRecognizeTextRequest()
        scan.recognitionLevel = .accurate
        scan.recognitionLanguages = ["zh-Hans", "zh-Hant"]
        scan.usesLanguageCorrection = false
        do { try VNImageRequestHandler(cgImage: image, options: [:]).perform([scan]) }
        catch { continue }
        guard let hits = scan.results, hits.count == 1,
              let candidate = hits[0].topCandidates(1).first else { continue }
        let token = candidate.string.filter { !$0.isWhitespace }
        guard token != original,
              token.range(of: #"^[\p{Han}]+$"#, options: .regularExpression) != nil else { continue }
        if short {
            guard candidate.confidence > row.confidence, token.count == original.count + 1,
                  token.contains(original) else { continue }
        } else {
            // Require independent margins to agree on longer low-score lines.
            let missing = token.difference(from: original)
            let insertion = missing.count == 1 && token.count == original.count + 1
                && (candidate.confidence > row.confidence || missing.allSatisfy { change in
                    if case let .insert(_, character, _) = change { return "的了吗呢啊".contains(character) }
                    return false
                })
            let stronger = candidate.confidence >= 0.95 && row.confidence <= 0.31
                && abs(token.count - original.count) <= 1
                && token.filter { "不没勿别无未零一二三四五六七八九十百千万".contains($0) }
                   == original.filter { "不没勿别无未零一二三四五六七八九十百千万".contains($0) }
            guard candidate.confidence >= max(0.5, row.confidence), insertion || stronger else { continue }
            votes[token, default: 0] += 1
            guard votes[token, default: 0] >= 2 else { continue }
        }
        return OCRObservation(text: candidate.string, confidence: candidate.confidence, bbox: b, source: row.source)
    }
    return row
}

let datesOnly = args.count == 5 && args[4] == "dates"
let handler = VNImageRequestHandler(cgImage: cropped, options: [:])
do {
    if !datesOnly { try handler.perform([request]) }
} catch {
    fputs("vision ocr failed: \(error)\n", stderr)
    exit(66)
}

var observations = (request.results ?? [])
    .compactMap { observation -> OCRObservation? in
        guard let candidate = observation.topCandidates(1).first else {
            return nil
        }
        let text = candidate.string.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.isEmpty {
            return nil
        }
        let box = observation.boundingBox
        // A glyph cut by the header is not a complete line. Incremental
        // tail reads retain their own overlap verification.
        if args.count == 5 && !args[4].hasPrefix("tail:") && box.maxY >= 0.9998 { return nil }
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

if args.count == 5 || bodyCrop {
    var retries = 0
    for i in observations.indices where retries < 6 {
        let row = observations[i]
        if row.confidence < 0.7 && row.text.count <= 10 && row.bbox.height * height >= 16 {
            observations[i] = refineShort(row)
            retries += 1
        }
    }
    for mark in dateRows() {
        let center = mark.bbox.y + mark.bbox.height / 2
        let sameLine = observations.indices.filter { i in
            let b = observations[i].bbox
            return abs(b.y + b.height / 2 - center) < max(b.height, mark.bbox.height) * 0.75
        }
        if sameLine.isEmpty { observations.append(mark); continue }
        guard sameLine.count == 1, let i = sameLine.first,
              mark.confidence >= 0.5,
              mark.text.range(of: #"^(?:[01]?\d|2[0-3]):[0-5]\d$"#, options: .regularExpression) != nil else { continue }
        let old = observations[i], b = old.bbox
        // A rotated time can be returned as unrelated glyphs. Only
        // trust the clock pass on a tightly coincident, centered box.
        let rotated = old.text.range(of: #"^[a-zA-Zぁ-ヿ0-9・·:：]+$"#, options: .regularExpression) != nil
            && old.text.range(of: #"[ぁ-ヿ]"#, options: .regularExpression) != nil
        let aligned = (mark.confidence >= 0.95 || rotated) && (3...6).contains(old.text.count)
            && (rotated || old.text.contains(where: { $0.isNumber }))
            && abs(b.x - mark.bbox.x) < mark.bbox.width * 0.16
            && abs(b.width - mark.bbox.width) < mark.bbox.width * 0.20
            && abs(b.height - mark.bbox.height) < mark.bbox.height * 0.42
            && abs((b.x + b.width / 2) * width - area.midX) < area.width * 0.015
        guard abs(b.x + b.width/2 - mark.bbox.x - mark.bbox.width/2) < mark.bbox.width * 0.35,
              b.width < mark.bbox.width * 1.6,
              aligned || old.text.range(of: #"^[0-9a-zA-Z]{1,2}[:：·・.][0-9a-zA-Z]{2}$"#, options: .regularExpression) != nil,
              old.text.range(of: #"^(?:[01]?\d|2[0-3]):[0-5]\d$"#, options: .regularExpression) == nil else { continue }
        observations[i] = mark
    }
    observations.sort {
        let dy = ($0.bbox.y + $0.bbox.height/2) - ($1.bbox.y + $1.bbox.height/2)
        return abs(dy) > 0.01 ? dy > 0 : $0.bbox.x < $1.bbox.x
    }
}
let encoder = JSONEncoder()
for observation in observations {
    guard let data = try? encoder.encode(observation),
          let line = String(data: data, encoding: .utf8) else {
        continue
    }
    print(line)
}
