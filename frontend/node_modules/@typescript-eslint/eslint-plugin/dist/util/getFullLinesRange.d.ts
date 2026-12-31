import type { TSESLint, TSESTree } from '@typescript-eslint/utils';
/**
 * Expands a range to cover its whole lines, including the trailing newline,
 * when nothing else shares those lines.
 */
export declare function getFullLinesRange(sourceCode: Readonly<TSESLint.SourceCode>, range: TSESTree.Range): TSESTree.Range | undefined;
