import Darwin
import Foundation

// The caller creates a private staging folder next to the destination.
// On replacement the old bundle moves into staging in the same operation.
guard CommandLine.arguments.count == 3 else {
    fputs("Expected the staged app and its build destination.\n", stderr)
    exit(2)
}
let staged = CommandLine.arguments[1]
let destination = CommandLine.arguments[2]
if renamex_np(staged, destination, UInt32(RENAME_EXCL)) == 0 { exit(0) }
guard errno == EEXIST else {
    perror("Cannot publish the macOS build")
    exit(1)
}

let existing = URL(fileURLWithPath: destination)
guard let kind = try? existing.resourceValues(forKeys: [.isDirectoryKey, .isSymbolicLinkKey]),
      kind.isDirectory == true, kind.isSymbolicLink == false,
      FileManager.default.fileExists(atPath: existing.appendingPathComponent("Contents/Info.plist").path) else {
    fputs("The build destination contains an unrelated file, directory or symlink.\n", stderr)
    exit(1)
}
guard renamex_np(staged, destination, UInt32(RENAME_SWAP)) == 0 else {
    perror("Cannot swap the macOS builds on this volume")
    exit(1)
}
