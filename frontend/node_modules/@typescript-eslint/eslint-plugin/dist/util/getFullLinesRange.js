"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.getFullLinesRange = getFullLinesRange;
/**
 * Expands a range to cover its whole lines, including the trailing newline,
 * when nothing else shares those lines.
 */
function getFullLinesRange(sourceCode, range) {
    const startLine = sourceCode.getLocFromIndex(range[0]).line;
    const endLine = sourceCode.getLocFromIndex(range[1]).line;
    const lineRangeStart = sourceCode.getIndexFromLoc({
        column: 0,
        line: startLine,
    });
    const lineRangeEnd = endLine < sourceCode.lines.length
        ? sourceCode.getIndexFromLoc({ column: 0, line: endLine + 1 })
        : sourceCode.text.length;
    return sourceCode.text.slice(...range).trim() ===
        sourceCode.text.slice(lineRangeStart, lineRangeEnd).trim()
        ? [lineRangeStart, lineRangeEnd]
        : undefined;
}
//# sourceMappingURL=getFullLinesRange.js.map