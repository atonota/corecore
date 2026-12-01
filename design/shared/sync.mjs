#!/usr/bin/env node
/* global process, console */
// Copies the shared design token file from the panel repository (AJA-4518, decision note AJA-4517).
//
// The panel repository (atonota/corecore-web) owns design/shared/tokens.json. This repository keeps a
// byte-for-byte copy in the same path. SOURCE.json records the panel commit and the SHA-256 digest.
// Never edit the copy by hand: change the panel, then copy again.
//
// Usage:
//   node design/shared/sync.mjs --source ../frontend          copies and writes SOURCE.json
//   node design/shared/sync.mjs --check                       the copy matches SOURCE.json
//   node design/shared/sync.mjs --check --source ../frontend  also the same bytes as the panel file
//
// The source may also come from the METAFRAPPE_FRONTEND_DIR environment variable.

import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
export const REPOSITORY = 'atonota/corecore-web';
export const FILE = 'design/shared/tokens.json';
// The merged branch of the panel repository. Only its commits may be recorded as the source.
const MAIN_BRANCH = 'main';
const COPY = join(here, 'tokens.json');
const RECORD = join(here, 'SOURCE.json');

const sha256 = (buffer) => createHash('sha256').update(buffer).digest('hex');

function parseArgs(argv) {
  const args = { check: false, source: process.env.METAFRAPPE_FRONTEND_DIR };
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === '--check') args.check = true;
    else if (argv[i] === '--source') {
      const value = argv[++i];
      // A missing value must stop the run. Otherwise --check would skip the source check in silence.
      if (!value || value.startsWith('--')) fail('--source bir klasör yolu ister. Örnek: --source ../frontend');
      args.source = value;
    }
    else throw new Error(`Bilinmeyen argüman: ${argv[i]}`);
  }
  return args;
}

function git(source, args) {
  return execFileSync('git', ['-C', source, ...args], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
}

function fail(message) {
  console.error(message);
  process.exit(1);
}

/**
 * The source must be the panel repository: one of its remotes points to atonota/corecore-web (the old address is also accepted until the move).
 * Without this, any folder with the same file path could be recorded as the panel source.
 * Returns the names of the remotes that point to the panel repository.
 */
function assertPanelRepository(source) {
  let remotes = '';
  try {
    remotes = git(source, ['remote', '-v']);
  } catch {
    fail(`Kaynak bir Git deposu değil: ${source}. Kaynak ${REPOSITORY} deposu olmalı.`);
  }
  // Transition: the old address is accepted until the repository move is done. Then remove it.
  const panel = /github\.com[:/](?:atonota\/corecore-web|metafrappe\/frontend)(?:\.git)?\s/;
  const names = remotes.split('\n').filter((line) => panel.test(`${line} `)).map((line) => line.split(/\s/)[0]);
  if (names.length === 0) fail(`Kaynak ${REPOSITORY} deposu değil: ${source}`);
  return [...new Set(names)];
}

/**
 * The commit must be on the main branch of the panel repository, as the last fetch saw it.
 * A local-only commit could be recorded otherwise, and nobody else could get it from the panel repository.
 */
function assertOnPanelMain(source, remoteNames, commit) {
  const onMain = remoteNames.some((name) => {
    try {
      git(source, ['merge-base', '--is-ancestor', commit, `refs/remotes/${name}/${MAIN_BRANCH}`]);
      return true;
    } catch {
      return false;
    }
  });
  if (!onMain) {
    fail(
      `Kaynak commit panelin ana dalında değil: ${commit}. Önce panel PR'ı birleşsin. ` +
        `Sonra kaynak klasörde "git fetch" çalıştırın ve ${MAIN_BRANCH} dalına geçin.`,
    );
  }
}

/** The file as stored in the recorded commit, not the working copy. */
function fileAt(source, commit) {
  return execFileSync('git', ['-C', source, 'show', `${commit}:${FILE}`], { stdio: ['ignore', 'pipe', 'ignore'] });
}

function check(source) {
  if (!existsSync(COPY) || !existsSync(RECORD)) fail('Kopya ya da SOURCE.json yok. Önce kopyalayın: node design/shared/sync.mjs --source ../frontend');
  const copy = readFileSync(COPY);
  const record = JSON.parse(readFileSync(RECORD, 'utf8'));
  if (record.repository !== REPOSITORY || record.file !== FILE) fail('SOURCE.json yanlış depoyu ya da dosyayı gösteriyor.');
  if (!/^[0-9a-f]{40}$/.test(record.commit ?? '')) fail('SOURCE.json commit kodu 40 karakterlik bir kod değil.');
  if (record.sha256 !== sha256(copy)) fail('Kopya SOURCE.json özetine uymuyor. Kopyayı elle değiştirmeyin.');
  if (source) {
    assertPanelRepository(source);
    if (!fileAt(source, record.commit).equals(copy)) fail(`Kopya, panelin ${record.commit} commit'indeki dosyadan farklı.`);
  }
  console.log('Ortak token kopyası SOURCE.json kaydına uyuyor.');
}

function copyFrom(source) {
  if (!source) fail('Kaynak klasör gerekli: --source ../frontend');
  const remoteNames = assertPanelRepository(source);
  const commit = git(source, ['rev-parse', 'HEAD']);
  assertOnPanelMain(source, remoteNames, commit);
  const original = fileAt(source, commit);
  writeFileSync(COPY, original);
  const record = { repository: REPOSITORY, commit, file: FILE, sha256: sha256(original) };
  writeFileSync(RECORD, `${JSON.stringify(record, null, 2)}\n`);
  console.log(`Kopyalandı: ${REPOSITORY} ${commit.slice(0, 12)}`);
}

const args = parseArgs(process.argv.slice(2));
if (args.check) check(args.source);
else copyFrom(args.source);
