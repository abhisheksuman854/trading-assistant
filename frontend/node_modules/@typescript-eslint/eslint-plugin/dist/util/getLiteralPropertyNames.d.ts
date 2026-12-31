import type * as ts from 'typescript';
/**
 * Gets the property names a key of the given type can be, e.g. `'a' | 1` gives `['a', '1']`.
 * Returns `null` unless every part of the type is a string or number literal.
 */
export declare function getLiteralPropertyNames(type: ts.Type): string[] | null;
