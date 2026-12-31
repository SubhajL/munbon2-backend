import fs from "node:fs";
import path from "node:path";
import ts from "typescript";
import { describe, expect, test } from "vitest";

const SRC_ROOT = path.resolve(__dirname, "..");
const CODE_FILE = /\.(?:[cm]?[jt]s|[jt]sx)$/;
const FULL_FORBIDDEN = /NEXT_PUBLIC_API_BASE_URL|modbus-serial|ModbusRTU/;
const CLIENT_FORBIDDEN =
  /localhost:3030|127\.0\.0\.1:3030|SCADA_GATE_CONTROL_URL|SCADA_WEB_ALLOW_OPERATOR_COMMANDS|BFF_WATER_PLANNING_URL/;

function walkSourceFiles(dir: string): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return walkSourceFiles(full);
    return (CODE_FILE.test(entry.name) || /\.(?:css|json)$/.test(entry.name)) &&
      !/\.(?:test|spec)\.(?:[cm]?[jt]s|[jt]sx)$/.test(entry.name)
      ? [full]
      : [];
  });
}

function isServerOnly(relPath: string): boolean {
  const normalized = relPath.replaceAll(path.sep, "/").replace(CODE_FILE, "");
  return (
    normalized.startsWith("app/api/") ||
    normalized === "lib/auth-route" ||
    /^lib\/[^/]+-proxy$/.test(normalized)
  );
}

function targetOf(importer: string, specifier: string): string {
  if (specifier.startsWith("@/")) return specifier.slice(2);
  if (specifier.startsWith("."))
    return path.posix.normalize(
      path.posix.join(path.posix.dirname(importer), specifier),
    );
  return specifier;
}

function clientViolations(relPath: string, source: string): string[] {
  if (isServerOnly(relPath)) return [];
  const hits: string[] = [];
  if (CLIENT_FORBIDDEN.test(source)) hits.push("server URL/env");
  if (!CODE_FILE.test(relPath)) return hits;
  const ast = ts.createSourceFile(
    relPath,
    source,
    ts.ScriptTarget.Latest,
    true,
  );
  const clientNames = new Set(["createApiClient"]);
  function checkImport(specifier: ts.Expression | undefined): void {
    if (
      specifier &&
      ts.isStringLiteralLike(specifier) &&
      isServerOnly(targetOf(relPath, specifier.text))
    )
      hits.push("runtime server import");
  }
  function visit(node: ts.Node): void {
    if (ts.isImportDeclaration(node)) {
      const clause = node.importClause;
      const bindings = clause?.namedBindings;
      const named =
        bindings && ts.isNamedImports(bindings) ? bindings.elements : undefined;
      const typeOnly =
        clause?.isTypeOnly ||
        (named &&
          named.length > 0 &&
          named.every((item) => item.isTypeOnly) &&
          !clause?.name);
      if (!typeOnly) checkImport(node.moduleSpecifier);
      for (const item of named ?? [])
        if ((item.propertyName ?? item.name).text === "createApiClient")
          clientNames.add(item.name.text);
    } else if (ts.isExportDeclaration(node)) {
      const named =
        node.exportClause && ts.isNamedExports(node.exportClause)
          ? node.exportClause.elements
          : undefined;
      if (
        !node.isTypeOnly &&
        !(named && named.length > 0 && named.every((item) => item.isTypeOnly))
      )
        checkImport(node.moduleSpecifier);
    } else if (
      ts.isImportEqualsDeclaration(node) &&
      !node.isTypeOnly &&
      ts.isExternalModuleReference(node.moduleReference)
    ) {
      checkImport(node.moduleReference.expression);
    } else if (ts.isCallExpression(node)) {
      const expression = node.expression;
      if (
        expression.kind === ts.SyntaxKind.ImportKeyword ||
        (ts.isIdentifier(expression) && expression.text === "require")
      )
        checkImport(node.arguments[0]);
      const name = ts.isIdentifier(expression)
        ? expression.text
        : ts.isPropertyAccessExpression(expression)
          ? expression.name.text
          : "";
      if (clientNames.has(name) && node.arguments.length) {
        const options = node.arguments[0];
        if (
          !ts.isObjectLiteralExpression(options) ||
          options.properties.some((item) => {
            if (ts.isSpreadAssignment(item)) return true;
            if (!item.name) return false;
            if (ts.isComputedPropertyName(item.name)) return true;
            return item.name.getText(ast).replace(/["']/g, "") === "baseUrl";
          })
        )
          hits.push("createApiClient baseUrl or opaque options");
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(ast);
  return hits;
}

describe("scada proxy boundary (static two-scope check)", () => {
  const files = walkSourceFiles(SRC_ROOT);
  test("full src contains no legacy public API origin or Modbus client", () => {
    expect(
      files
        .filter((file) => FULL_FORBIDDEN.test(fs.readFileSync(file, "utf8")))
        .map((file) => path.relative(SRC_ROOT, file)),
    ).toEqual([]);
  });
  test("client source contains no direct SCADA URL, server imports, or explicit/opaque origin overrides", () => {
    const hits = files.flatMap((file) => {
      const rel = path.relative(SRC_ROOT, file);
      return clientViolations(rel, fs.readFileSync(file, "utf8")).map(
        (hit) => `${rel}: ${hit}`,
      );
    });
    expect(hits).toEqual([]);
  });
  test.each([
    'import "@/lib/scada-proxy";',
    'import "@/lib/control-plans-proxy";',
    'import("@/lib/scada-proxy");',
    'const proxy = require("@/lib/scada-proxy");',
    'export { proxyScadaSites } from "@/lib/scada-proxy";',
    'import { toNextResponse } from "@/lib/auth-route";',
    'const x = process.env.BFF_WATER_PLANNING_URL;',
    'const opts = { baseUrl: "http://other" }; createApiClient(opts);',
    "createApiClient({ ...opts });",
    'createApiClient({ baseUrl: "http://other" });',
    'import { createApiClient as makeClient } from "@/lib/api"; makeClient(opts);',
  ])("boundary rejects prohibited runtime form %s", (source) => {
    expect(clientViolations("app/page.tsx", source).length).toBeGreaterThan(0);
  });
  test("type-only imports and transparent default-origin client construction are allowed", () => {
    expect(
      clientViolations(
        "app/page.tsx",
        'import type { SessionUser } from "@/lib/auth-proxy"; createApiClient({ getToken });',
      ),
    ).toEqual([]);
  });
});
