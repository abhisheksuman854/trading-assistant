"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.getTypeConstituentTokens = getTypeConstituentTokens;
const eslint_utils_1 = require("@typescript-eslint/utils/eslint-utils");
/**
 * Finds the tokens to remove along with a union or intersection constituent:
 * the `|` or `&` operator next to it, and any parentheses around it.
 */
function getTypeConstituentTokens(sourceCode, constituentNode) {
    const getOperatorToken = (where, at) => sourceCode[`getTokens${where}`](constituentNode, {
        filter: token => ['&', '|'].includes(token.value) &&
            constituentNode.parent.range[0] <= token.range[0] &&
            token.range[1] <= constituentNode.parent.range[1],
    }).at(at);
    const operatorBeforeToken = getOperatorToken('Before', -1);
    if (operatorBeforeToken) {
        const bracketBeforeTokens = sourceCode.getTokensBetween(operatorBeforeToken, constituentNode);
        return {
            bracketAfterTokens: sourceCode.getTokensAfter(constituentNode, {
                count: bracketBeforeTokens.length,
            }),
            bracketBeforeTokens,
            operatorAfterToken: undefined,
            operatorBeforeToken,
        };
    }
    const operatorAfterToken = (0, eslint_utils_1.nullThrows)(getOperatorToken('After', 0), eslint_utils_1.NullThrowsReasons.MissingToken('union or intersection token', 'constituent'));
    const bracketAfterTokens = sourceCode.getTokensBetween(constituentNode, operatorAfterToken);
    return {
        bracketAfterTokens,
        bracketBeforeTokens: sourceCode.getTokensBefore(constituentNode, {
            count: bracketAfterTokens.length,
        }),
        operatorAfterToken,
        operatorBeforeToken: undefined,
    };
}
//# sourceMappingURL=getTypeConstituentTokens.js.map