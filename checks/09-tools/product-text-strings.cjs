#!/usr/bin/env node
// product-text-strings.cjs: list the text a person can see in TypeScript, JavaScript and JSON files.
// It reads each file with the real TypeScript parser, so it sees constants, attributes and shared
// packages that a pattern search misses. product-text-check.py is its only caller.
//
//   node product-text-strings.cjs <path to typescript.js>
//   stdin:  {"files": [{"path", "source"}], "skip_inside": ["data-details"],
//            "supporting": {"names": ["helper", "ListRow.meta"], "parts": ["FieldDescription"], "controls": ["TextField"]}}
//   stdout: {"texts": [{"path", "line", "text"}],
//            "supporting": [{"path", "line", "text", "part", "label", "actions", "form": [name, controls, explained]}]}
//
// Supporting text explains another piece of text: a helper under a field, the body of an empty state.
// It is found by the project's own property names (`names`) and components (`parts`), and is listed with
// the label it sits with. Constants are followed inside the same file only.
//
// What counts as text on screen:
//   - words between tags, joined with the values beside them: `Stops at {limit}.` is "Stops at {…}."
//   - a string in a place that holds text (label, title, placeholder, message …)
//   - any other string that reads as a sentence: a capital and a space, or 3+ words and an end mark
// Imports, types, keys, class names, console calls and schema `.describe()` notes are left out.
"use strict";
const fs = require("node:fs");
const path = require("node:path");

const ts = require(path.resolve(process.argv[2]));
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const skipInside = new Set(input.skip_inside || []);

const TEXT_NAMES = new Set([
  "label", "title", "subtitle", "heading", "description", "placeholder", "alt", "hint", "help", "helper", "helpText",
  "summary", "text", "message", "caption", "tooltip", "body", "aria-label", "aria-description", "aria-placeholder",
  "aria-roledescription", "aria-valuetext", "ariaLabel",
]);
const LABELS = ["label", "title", "heading", "aria-label"];
const ACTIONS = /^(action|actionLabel|confirmLabel|buttonLabel|primaryAction)$/;
const supporting = input.supporting || {};
const supportNames = new Set(supporting.names || []), supportParts = new Set(supporting.parts || []);
const controlNames = new Set(supporting.controls || []);
const CODE_ATTRS = /^(class|className|id|key|href|src|to|type|role|rel|target|style|name|value|htmlFor|d|viewBox|data-.*)$/;
const SQL = /^(SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|WITH|BEGIN|COMMIT)\b/;
const GAP = "{…}";

const tidy = (s) => s.replace(/\s+/g, " ").trim();
const hasWords = (s) => /\p{L}{2,}/u.test(s.replaceAll(GAP, ""));
const nameOf = (n) => (n && (ts.isIdentifier(n) || ts.isStringLiteral(n)) ? n.text : n && ts.isJsxNamespacedName?.(n) ? n.getText() : "");

function readsAsSentence(s) {
  if (SQL.test(s)) return false;
  if (/^[\p{Lu}“"'(]/u.test(s) && /\s/.test(s) && /\p{Ll}/u.test(s)) return true;
  return /[.!?]$/.test(s) && s.split(" ").length >= 3;
}

/** The text of a string or template, with a gap where a value goes; null for anything else. */
function literal(n) {
  if (ts.isStringLiteral(n) || ts.isNoSubstitutionTemplateLiteral(n)) return n.text;
  if (ts.isTemplateExpression(n)) return n.head.text + n.templateSpans.map((s) => GAP + s.literal.text).join("");
  return null;
}

/** Whether a string sits in a place that holds text ("text"), never does ("code"), or could be either. */
function place(n) {
  let p = n.parent;
  // Look through `cond ? "a" : "b"`, `x ?? "a"`, brackets and `as const` to where the value lands.
  while (p && (ts.isConditionalExpression(p) || ts.isParenthesizedExpression(p) || ts.isBinaryExpression(p)
    || ts.isAsExpression(p) || ts.isSatisfiesExpression(p) || ts.isJsxExpression(p))) {
    if (ts.isConditionalExpression(p) && p.condition === n) return "code";
    if (ts.isBinaryExpression(p) && /^[=!]==?$|^in$/.test(p.operatorToken.getText())) return "code";
    n = p;
    p = p.parent;
  }
  if (!p) return "either";
  if (ts.isJsxAttribute(p)) {
    const name = p.name.getText();
    return TEXT_NAMES.has(name) ? "text" : CODE_ATTRS.test(name) ? "code" : "either";
  }
  if (ts.isPropertyAssignment(p)) return p.name === n ? "code" : TEXT_NAMES.has(nameOf(p.name)) ? "text" : "either";
  if (ts.isImportDeclaration(p) || ts.isExportDeclaration(p) || ts.isExternalModuleReference(p) || ts.isLiteralTypeNode(p)
    || ts.isElementAccessExpression(p) || ts.isCaseClause(p) || ts.isTaggedTemplateExpression(p) || ts.isEnumMember(p) && p.name === n) return "code";
  if (ts.isCallExpression(p)) {
    const callee = p.expression.getText();
    if (/^console\.|\.describe$|^(require|import)$/.test(callee)) return "code";
  }
  return "either";
}

function read(file, source) {
  const json = /\.json$/i.test(file);
  const kind = json ? ts.ScriptKind.JSON : /\.[jt]sx$/i.test(file) ? ts.ScriptKind.TSX : /\.[cm]?js$/i.test(file) ? ts.ScriptKind.JSX : ts.ScriptKind.TS;
  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, kind);
  const found = [], supports = [], forms = new Map(), constants = new Map();
  const add = (raw, pos) => {
    const text = tidy(raw);
    if (!hasWords(text)) return;
    const lead = raw.length - raw.trimStart().length;
    found.push({ path: file, line: sf.getLineAndCharacterOfPosition(pos + lead).line + 1, text });
  };

  /** Text between tags: runs of words and values are one sentence; a nested element ends the run. */
  function children(list) {
    let run = "", at = -1;
    const flush = () => { if (at >= 0) add(run, at); run = ""; at = -1; };
    for (const c of list) {
      if (ts.isJsxText(c)) {
        // The run starts at its first words, so the line number points at them.
        if (at < 0 && c.text.trim()) { at = c.pos; run = c.text; } else run += c.text;
      } else if (ts.isJsxExpression(c)) {
        const lit = c.expression ? literal(c.expression) : "";
        if (at < 0 && c.expression) { at = c.getStart(sf); run = ""; }
        run += lit === null ? GAP : lit;
        if (lit === null) visit(c.expression);
      } else { flush(); visit(c); }
    }
    flush();
  }

  /** Every wording a value can show: both sides of a choice, and a constant from this file. */
  function wordings(n, depth = 0) {
    if (!n || depth > 8) return [];
    const lit = literal(n);
    if (lit !== null) return [lit];
    const next = (...list) => list.flatMap((x) => wordings(x, depth + 1));
    if (ts.isJsxExpression(n) || ts.isParenthesizedExpression(n) || ts.isAsExpression(n)) return next(n.expression);
    if (ts.isConditionalExpression(n)) return next(n.whenTrue, n.whenFalse);
    if (ts.isBinaryExpression(n)) {
      const op = n.operatorToken.kind;
      if (op === ts.SyntaxKind.AmpersandAmpersandToken) return next(n.right);
      return op === ts.SyntaxKind.BarBarToken || op === ts.SyntaxKind.QuestionQuestionToken ? next(n.left, n.right) : [];
    }
    if (ts.isIdentifier(n)) return next(constants.get(n.text));
    if (ts.isJsxElement(n) || ts.isJsxFragment(n)) return inside(n.children, depth + 1);
    return [];
  }

  /** The wordings of an element's content. Words and values join up; a choice gives one wording each. */
  function inside(list, depth) {
    let all = [""];
    for (const c of list) {
      const parts = ts.isJsxText(c) ? [c.text] : ts.isJsxExpression(c) && !c.expression ? [""] : wordings(c, depth);
      const options = parts.length ? parts : ts.isJsxExpression(c) ? [GAP] : [""];
      all = all.flatMap((a) => options.map((o) => a + o)).slice(0, 8);
    }
    return all;
  }

  const attrsOf = (el) => new Map(el.attributes.properties.filter((a) => ts.isJsxAttribute(a) && a.initializer)
    .map((a) => [a.name.getText(), a.initializer]));
  const firstLabel = (values) => LABELS.flatMap((k) => wordings(values.get(k))).map(tidy).find(hasWords) || "";
  const actionsIn = (values) => [...values].filter(([k]) => ACTIONS.test(k)).flatMap(([, v]) => wordings(v)).map(tidy).filter(hasWords);
  const isSupport = (owner, name) => supportNames.has(name) || supportNames.has(`${owner}.${name}`);

  /** The label nearest to a component such as <FieldDescription>: the first words in the group around it. */
  function labelAround(el) {
    for (let p = el.parent, up = 0; p && up < 4; p = p.parent, up++) {
      if (!ts.isJsxElement(p)) continue;
      const own = firstLabel(attrsOf(p.openingElement));
      if (own) return own;
      for (const c of p.children) {
        if (c.end > el.pos) break;
        // A long run of words is more explanation, not the label.
        const text = (ts.isJsxText(c) ? [c.text] : wordings(c)).map(tidy).find((t) => hasWords(t) && t.split(" ").length <= 8);
        if (text) return text;
      }
    }
    return "";
  }

  function addSupport(values, node, part, label, actions, form) {
    for (const text of new Set(values.map(tidy))) {
      // One word beside a label is a value, such as "Optional", not an explanation.
      if (hasWords(text) && text.replaceAll(GAP, "").trim().split(/\s+/).length > 1) {
        supports.push({ path: file, line: sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1, text, part, label, actions, form });
      }
    }
  }

  /** The function a control is written in, which stands for its form. */
  function formOf(n) {
    for (let p = n.parent; p; p = p.parent) {
      const name = ts.isFunctionDeclaration(p) ? p.name : (ts.isArrowFunction(p) || ts.isFunctionExpression(p))
        && ts.isVariableDeclaration(p.parent) ? p.parent.name : null;
      if (name && /^\p{Lu}/u.test(name.getText(sf))) {
        const key = name.getText(sf);
        if (!forms.has(key)) forms.set(key, [key, 0, 0]);
        return forms.get(key);
      }
    }
    return null;
  }

  function support(n) {
    if (ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)) {
      const owner = n.tagName.getText(sf), values = attrsOf(n);
      const names = [...values.keys()].filter((k) => isSupport(owner, k));
      const whole = ts.isJsxOpeningElement(n) ? n.parent : n;
      const isPart = supportParts.has(owner) && ts.isJsxElement(whole);
      const form = isPart || controlNames.has(owner) ? formOf(n) : null;
      if (form && controlNames.has(owner)) {
        form[1]++;
        const holds = (x) => (ts.isJsxOpeningElement(x) && supportParts.has(x.tagName.getText(sf))) || !!ts.forEachChild(x, (c) => holds(c) || undefined);
        if (names.length || holds(whole)) form[2]++;
      }
      for (const k of names) addSupport(wordings(values.get(k)), values.get(k), `${owner}.${k}`, firstLabel(values), actionsIn(values), form);
      if (isPart) addSupport(inside(whole.children, 0), n, owner, labelAround(whole), [], form);
    } else if (ts.isObjectLiteralExpression(n) && !json) {
      const values = new Map(n.properties.filter(ts.isPropertyAssignment).map((p) => [nameOf(p.name), p.initializer]));
      const label = firstLabel(values);
      if (label) for (const [k, v] of values) if (supportNames.has(k)) addSupport(wordings(v), v, k, label, actionsIn(values), null);
    }
  }

  function visit(n) {
    if (ts.isPropertyAssignment(n) && skipInside.has(nameOf(n.name))) return;
    support(n);
    if (ts.isJsxElement(n)) {
      const attrs = n.openingElement.attributes.properties;
      if (attrs.some((a) => a.name && skipInside.has(a.name.getText()))) return;
      visit(n.openingElement);
      children(n.children);
      return;
    }
    if (ts.isJsxFragment(n)) return children(n.children);
    const raw = literal(n);
    if (raw !== null) {
      const where = json ? (ts.isPropertyAssignment(n.parent) && n.parent.name === n ? "code" : "text") : place(n);
      const text = tidy(raw);
      const shown = where === "text" ? /^\p{Lu}/u.test(text) || /\s/.test(text) : where === "either" && readsAsSentence(text);
      if (shown) add(raw, n.getStart(sf));
    }
    ts.forEachChild(n, visit);
  }
  if (supportNames.size || supportParts.size) {
    (function gather(n) {
      if (ts.isVariableDeclaration(n) && ts.isIdentifier(n.name) && n.initializer && !constants.has(n.name.text)) constants.set(n.name.text, n.initializer);
      ts.forEachChild(n, gather);
    })(sf);
  }
  visit(sf);
  return { texts: found, supporting: supports };
}

const all = input.files.map((f) => read(f.path, f.source));
process.stdout.write(JSON.stringify({ texts: all.flatMap((r) => r.texts), supporting: all.flatMap((r) => r.supporting) }));
