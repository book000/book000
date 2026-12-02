"""corepack を廃止し pnpm 公式イメージから pnpm を導入する形へ変換する codemod。

使い方: python3 remove_corepack.py [--dry-run] <対象リポジトリのディレクトリ>

完全に一致するファイルだけを変換し、一致しないものは書き換えずに理由つきで報告する。
終了コードは、正常終了が 0 (変換できないファイルがあっても 0)、引数不正が 2。
"""

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass

STATUS_CHANGED = 'changed'
STATUS_UNCHANGED = 'unchanged (no corepack)'
STATUS_SKIPPED = 'skipped'

REASON_MULTI_STAGE = 'multi-stage Dockerfile is not supported'
REASON_NO_FROM = 'no FROM line found'
REASON_UNRECOGNIZED_FROM = 'unrecognized FROM line'
REASON_DOCKERFILE_PATTERN = 'corepack lines do not match the expected pattern'
REASON_DEVCONTAINER_SEQUENCE = 'expected corepack install sequence does not appear exactly once'
REASON_COREPACK_REMAINS = 'unexpected corepack usage remains after replacement'
REASON_NO_VERSION = 'packageManager in package.json is not a pnpm version'
REASON_NOT_UTF8 = 'file is not valid UTF-8'
REASON_SYMLINK = 'symlink is not supported'

COREPACK_PAIR = ('  npm install -g corepack@latest && \\', '  corepack enable')
CONTINUATION = ' && \\'
DEVCONTAINER_SEQUENCE = 'sudo npm install -g corepack@latest && sudo corepack enable && corepack install'

PNPM_VERSION_RE = re.compile(r'^pnpm@(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)(?:\+.*)?$')
FROM_LINE_RE = re.compile(r'^FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+\S+)?\s*$', re.IGNORECASE)
SKIP_DIRS = {'.git', 'node_modules'}


@dataclass(frozen=True)
class Result:
    status: str
    path: str
    reason: str | None = None


def parse_pnpm_version(package_json_text):
    """package.json の packageManager から pnpm のバージョン (ハッシュ部分を除く) を返す。取れなければ None。"""
    try:
        package_manager = json.loads(package_json_text).get('packageManager')
    except (json.JSONDecodeError, AttributeError):
        return None
    if not isinstance(package_manager, str):
        return None
    matched = PNPM_VERSION_RE.match(package_manager)
    return matched.group(1) if matched else None


def _body(line):
    return line.rstrip('\r\n')


def _eol(line):
    return '\r\n' if line.endswith('\r\n') else '\n'


def transform_dockerfile(text, version):
    """単一ステージの Dockerfile を変換する。戻り値は (変換後テキスト, None) か (None, スキップ理由)。"""
    lines = text.splitlines(keepends=True)

    from_indexes = [i for i, line in enumerate(lines) if re.match(r'\s*FROM\b', line, re.IGNORECASE)]
    if not from_indexes:
        return None, REASON_NO_FROM
    if len(from_indexes) > 1:
        return None, REASON_MULTI_STAGE
    from_index = from_indexes[0]

    pair_indexes = [
        i for i in range(len(lines) - 1)
        if _body(lines[i]) == COREPACK_PAIR[0] and _body(lines[i + 1]) == COREPACK_PAIR[1]
    ]
    corepack_lines = [line for line in lines if 'corepack' in line]
    if len(pair_indexes) != 1 or len(corepack_lines) != 2:
        return None, REASON_DOCKERFILE_PATTERN
    pair_index = pair_indexes[0]
    if pair_index <= from_index or not _body(lines[pair_index - 1]).endswith(CONTINUATION):
        return None, REASON_DOCKERFILE_PATTERN

    from_match = FROM_LINE_RE.match(_body(lines[from_index]))
    if not from_match:
        return None, REASON_UNRECOGNIZED_FROM
    suffix = '-alpine' if 'alpine' in from_match.group(1).lower() else ''

    previous = lines[pair_index - 1]
    eol = _eol(previous)
    last_run_line = _body(previous)[:-len(CONTINUATION)] + eol
    following = lines[pair_index + 2:]
    inserted = [
        eol,
        'COPY --from=pnpm /opt/pnpm /opt/pnpm' + eol,
        'RUN ln -s /opt/pnpm/pnpm /usr/local/bin/pnpm' + eol,
    ]
    if following and _body(following[0]) != '':
        inserted.append(eol)

    pnpm_stage = ['FROM ghcr.io/pnpm/pnpm:' + version + suffix + ' AS pnpm' + eol, eol]
    out = [
        *lines[:from_index],
        *pnpm_stage,
        *lines[from_index:pair_index - 1],
        last_run_line,
        *inserted,
        *following,
    ]
    return ''.join(out), None


def transform_devcontainer(text, version):
    """devcontainer.json の postCreateCommand を変換する。JSON としては解釈せず、文字列置換だけを行う。"""
    if text.count(DEVCONTAINER_SEQUENCE) != 1:
        return None, REASON_DEVCONTAINER_SEQUENCE
    out = text.replace(DEVCONTAINER_SEQUENCE, 'sudo npm install -g pnpm@' + version)
    out = out.replace('corepack install && ', '')
    if 'corepack' in out:
        return None, REASON_COREPACK_REMAINS
    return out, None


def _is_dockerfile(name):
    return name == 'Dockerfile' or name.startswith('Dockerfile.') or name.endswith('.Dockerfile')


def _is_devcontainer(rel_path):
    parts = rel_path.split('/')
    if rel_path in ('.devcontainer.json', '.devcontainer/devcontainer.json'):
        return True
    return len(parts) == 3 and parts[0] == '.devcontainer' and parts[2] == 'devcontainer.json'


def _find_targets(target_dir):
    targets = []
    for dirpath, dirnames, filenames in os.walk(target_dir):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            rel = os.path.relpath(os.path.join(dirpath, name), target_dir).replace(os.sep, '/')
            if _is_dockerfile(name):
                targets.append((rel, transform_dockerfile))
            elif _is_devcontainer(rel):
                targets.append((rel, transform_devcontainer))
    return sorted(targets, key=lambda target: target[0])


def _read_version(target_dir):
    path = os.path.join(target_dir, 'package.json')
    if not os.path.isfile(path):
        return None
    with open(path, encoding='utf-8') as f:
        return parse_pnpm_version(f.read())


def run(target_dir, dry_run):
    """target_dir 配下の対象ファイルを変換し、ファイルごとの結果を返す。dry_run が真なら書き換えない。"""
    version = _read_version(target_dir)
    results = []
    for rel, transform in _find_targets(target_dir):
        path = os.path.join(target_dir, rel)
        # リンク先が対象ディレクトリの外にあり得るため、シンボリックリンクは読み書きしない
        if os.path.islink(path):
            results.append(Result(STATUS_SKIPPED, rel, REASON_SYMLINK))
            continue
        try:
            with open(path, encoding='utf-8', newline='') as f:
                text = f.read()
        except UnicodeDecodeError:
            results.append(Result(STATUS_SKIPPED, rel, REASON_NOT_UTF8))
            continue
        if 'corepack' not in text:
            results.append(Result(STATUS_UNCHANGED, rel))
            continue
        if version is None:
            results.append(Result(STATUS_SKIPPED, rel, REASON_NO_VERSION))
            continue
        converted, reason = transform(text, version)
        if converted is None:
            results.append(Result(STATUS_SKIPPED, rel, reason))
            continue
        if not dry_run:
            with open(path, 'w', encoding='utf-8', newline='') as f:
                f.write(converted)
        results.append(Result(STATUS_CHANGED, rel))
    return results


def main(argv):
    parser = argparse.ArgumentParser(description='Replace corepack with the official pnpm image in Dockerfiles and devcontainer.json.')
    parser.add_argument('target_dir', help='target repository directory')
    parser.add_argument('--dry-run', action='store_true', help='report only, do not write files')
    args = parser.parse_args(argv)
    if not os.path.isdir(args.target_dir):
        print('Target directory does not exist: ' + args.target_dir, file=sys.stderr)
        return 2
    results = run(args.target_dir, args.dry_run)
    for result in results:
        suffix = ' (' + result.reason + ')' if result.reason else ''
        print(result.status + ': ' + result.path + suffix)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
