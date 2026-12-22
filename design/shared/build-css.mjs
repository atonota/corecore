#!/usr/bin/env node
/* global process, console */
// Writes the token section of every target CSS file from the shared copy (AJA-4518).
//
// The section sits between `/* tokens:start */` and `/* tokens:end */`. Only that section changes.
// Values come from design/shared/tokens.json, a byte-for-byte copy of the panel file.
// Targets, selectors and local variable names are in design/shared/targets.json.
// A target with "format": "ftl" is an email template (AJA-4511). Its section sits between
// `<#-- tokens:start -->` and `<#-- tokens:end -->` and holds one FreeMarker assign block.
// Email readers draw px values only, so that section keeps the px values of the copy.
//
// Usage:
//   node design/shared/build-css.mjs           rewrites the sections
//   node design/shared/build-css.mjs --check   writes nothing; exits with 1 if a section differs

import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '..', '..');
const START = '/* tokens:start */';
const END = '/* tokens:end */';
const NOTE_TEXT =
  'Generated section. Do not edit by hand. design/shared/build-css.mjs writes it from design/shared/tokens.json, a copy of the panel file (atonota/corecore-web).';
const NOTE = `/* ${NOTE_TEXT} */`;
const FTL_START = '<#-- tokens:start -->';
const FTL_END = '<#-- tokens:end -->';

/** The start and end markers of a target's generated section. */
function markers(target) {
  return target.format === 'ftl' ? [FTL_START, FTL_END] : [START, END];
}

/** A FreeMarker string literal. Values hold no line break, so only the quote and the backslash need escapes. */
function ftlString(value) {
  if (/[\r\n]/.test(value)) throw new Error(`FTL değerinde satır sonu var: ${value}`);
  return `"${value.replace(/[\\"]/g, (c) => `\\${c}`)}"`;
}

/** One assign block with the light values. An email has no dark mode and no pointer or motion setting. */
function renderFtl(target, tokens) {
  const body = Object.entries(target.map).map(([name, key]) => `${target.indent}${name} = ${ftlString(tokens.light[key])}`);
  return [FTL_START, `<#-- ${NOTE_TEXT} -->`, '<#assign', ...body, '>', FTL_END].join('\n');
}

/** Turns a px font or space value into rem, so the user's browser text size is kept. 1rem = 16px. */
function toRem(value) {
  const match = /^(-?\d+(?:\.\d+)?)px$/.exec(value);
  if (!match) throw new Error(`rem'e çevrilemeyen değer: ${value}`);
  return `${Number(match[1]) / 16}rem`;
}

/** Local name and shared key pairs for one target, in output order. */
function pairs(target, section) {
  if (target.map) return Object.entries(target.map).filter(([, key]) => key in section);
  return Object.keys(section)
    .sort()
    .map((key) => [`${target.prefix}${key}`, key]);
}

function lines(target, section, depth) {
  const pad = target.indent.repeat(depth);
  const rem = new Set(target.rem ?? []);
  return pairs(target, section).map(([name, key]) => `${pad}--${name}: ${rem.has(key) ? toRem(section[key]) : section[key]};`);
}

function rule(target, selector, section, depth = 0) {
  const body = lines(target, section, depth + 1);
  if (body.length === 0) return null;
  const pad = target.indent.repeat(depth);
  return [`${pad}${selector} {`, ...body, `${pad}}`].join('\n');
}

function media(target, query, selector, section) {
  const inner = rule(target, selector, section, 1);
  return inner ? `@media ${query} {\n${inner}\n}` : null;
}

export function renderSection(target, tokens) {
  const missing = Object.values(target.map ?? {}).filter((key) => !(key in tokens.light));
  if (missing.length) throw new Error(`${target.file}: ortak dosyada olmayan ad: ${missing.join(', ')}`);
  if (target.format === 'ftl') {
    if (!target.map) throw new Error(`${target.file}: FTL hedefi ad eşlemesi (map) ister.`);
    return renderFtl(target, tokens);
  }
  const parts = [rule(target, target.root, tokens.light)];
  if (target.dark?.selector) parts.push(rule(target, target.dark.selector, tokens.dark));
  if (target.dark?.media) parts.push(media(target, target.dark.media, target.root, tokens.dark));
  parts.push(media(target, '(any-pointer: coarse)', target.root, tokens.coarse));
  parts.push(media(target, '(prefers-reduced-motion: reduce)', target.root, tokens.reducedMotion));
  return [START, NOTE, parts.filter(Boolean).join('\n\n'), END].join('\n');
}

export function rewrite(css, section, file, [startMark, endMark] = [START, END]) {
  const start = css.indexOf(startMark);
  const end = css.indexOf(endMark);
  if (start < 0 || end < start) throw new Error(`${file}: ${startMark} ve ${endMark} işaretleri bulunamadı.`);
  return css.slice(0, start) + section + css.slice(end + endMark.length);
}

function main() {
  const check = process.argv.slice(2).includes('--check');
  const tokens = JSON.parse(readFileSync(join(here, 'tokens.json'), 'utf8'));
  const { targets } = JSON.parse(readFileSync(join(here, 'targets.json'), 'utf8'));
  const stale = [];
  for (const target of targets) {
    const path = resolve(root, target.file);
    const css = readFileSync(path, 'utf8');
    const next = rewrite(css, renderSection(target, tokens), target.file, markers(target));
    if (next === css) continue;
    if (check) stale.push(target.file);
    else writeFileSync(path, next);
  }
  if (stale.length) {
    console.error(`Token bölümü kopyadan farklı: ${stale.join(', ')}\nŞunu çalıştırın: node design/shared/build-css.mjs`);
    process.exit(1);
  }
  console.log(check ? 'Token bölümleri günceldir.' : 'Token bölümleri yazıldı.');
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main();
