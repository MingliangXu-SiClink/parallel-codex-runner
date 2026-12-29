/// Geometry shared by the WebKit tabs, SwiftUI list and comparison readers.
/// The same role and printed number have the same mark, even after reordering.
struct AnswerIdentity: Encodable, Equatable, Sendable {
    struct Stroke: Encodable, Equatable, Sendable {
        let x, y, w, h, angle: Int

        init(_ x: Int, _ y: Int, _ w: Int, _ h: Int, _ angle: Int = 0) {
            self.x = x
            self.y = y
            self.w = w
            self.h = h
            self.angle = angle
        }
    }

    let color: Int
    let strokes: [Stroke]

    static func mark(position: Int, synthesis: Bool) -> Self {
        let shapes = synthesis ? layers : candidates
        let index = max(1, position) - 1
        let (cycle, shape) = index.quotientAndRemainder(dividingBy: shapes.count)
        // Rotate the palette for the next set of shapes in a large run.
        let color = shapes[(shape + cycle) % shapes.count].color
        return Self(color: color, strokes: shapes[shape].strokes)
    }

    private static let candidates = [
        Self(color: 0x5578CA, strokes: [Stroke(6, 6, 7, 7), Stroke(14, 6, 7, 7), Stroke(6, 14, 7, 7), Stroke(14, 14, 7, 7)]),
        Self(color: 0x228F80, strokes: [Stroke(4, 12, 4, 11, 24), Stroke(10, 10, 4, 17, 24), Stroke(16, 8, 4, 11, 24)]),
        Self(color: 0x9565B8, strokes: [Stroke(10, 4, 4, 8, 90), Stroke(4, 10, 4, 8), Stroke(16, 10, 4, 8), Stroke(10, 16, 4, 8, 90)]),
        Self(color: 0xCD7451, strokes: [0, 45, 90, 135].map { Stroke(10, 10, 4, 18, $0) }),
        Self(color: 0x4182A2, strokes: [Stroke(4, 10, 4, 9), Stroke(10, 10, 4, 18), Stroke(16, 10, 4, 9)]),
        Self(color: 0xB36684, strokes: [Stroke(10, 5, 8, 8), Stroke(5, 14, 8, 8), Stroke(15, 14, 8, 8)])
    ]

    private static let layers = [
        Self(color: 0x8171C3, strokes: [5, 10, 15].flatMap(chevron)),
        Self(color: 0x646FC0, strokes: [Stroke(6, 6, 10, 3, -25), Stroke(14, 6, 10, 3, 25)]
            + chevron(10) + chevron(15)),
        Self(color: 0x9C609F, strokes: [Stroke(10, 4, 5, 5)] + chevron(9) + chevron(15))
    ]

    private static func chevron(_ y: Int) -> [Stroke] {
        [Stroke(6, y, 10, 3, 25), Stroke(14, y, 10, 3, -25)]
    }
}
