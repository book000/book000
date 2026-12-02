"""remove_corepack.py のテスト。

実行: python3 -m unittest discover -s codemods/remove-corepack -v
"""

import os
import tempfile
import unittest

import remove_corepack as rc

# パイロット (tomacheese/watch-jcb) の Dockerfile を縮めたもの
DOCKERFILE = r"""FROM node:26-alpine

ENV PNPM_HOME="/pnpm"
ENV PATH="$PNPM_HOME/bin:$PATH"

# hadolint ignore=DL3018
RUN apk update && \
  apk upgrade && \
  apk add --update --no-cache tzdata && \
  cp /usr/share/zoneinfo/Asia/Tokyo /etc/localtime && \
  echo "Asia/Tokyo" > /etc/timezone && \
  apk del tzdata && \
  npm install -g corepack@latest && \
  corepack enable

WORKDIR /app

COPY pnpm-lock.yaml package.json pnpm-workspace.yaml ./
"""

DOCKERFILE_EXPECTED = r"""FROM ghcr.io/pnpm/pnpm:12.24.0-alpine AS pnpm

FROM node:26-alpine

ENV PNPM_HOME="/pnpm"
ENV PATH="$PNPM_HOME/bin:$PATH"

# hadolint ignore=DL3018
RUN apk update && \
  apk upgrade && \
  apk add --update --no-cache tzdata && \
  cp /usr/share/zoneinfo/Asia/Tokyo /etc/localtime && \
  echo "Asia/Tokyo" > /etc/timezone && \
  apk del tzdata

COPY --from=pnpm /opt/pnpm /opt/pnpm
RUN ln -s /opt/pnpm/pnpm /usr/local/bin/pnpm

WORKDIR /app

COPY pnpm-lock.yaml package.json pnpm-workspace.yaml ./
"""

# パイロット (watch-jcb など) の devcontainer.json の postCreateCommand を含む形
DEVCONTAINER = (
    '{\n'
    '  // コメントは保たれる\n'
    '  "name": "x",\n'
    '  "postCreateCommand": "sudo npm uninstall -g pnpm yarn && sudo git config --system --add safe.directory ${containerWorkspaceFolder} && sudo chown node node_modules .pnpm-store && sudo npm install -g corepack@latest && sudo corepack enable && corepack install && pnpm install",\n'
    '  "waitFor": "postCreateCommand"\n'
    '}\n'
)

DEVCONTAINER_EXPECTED = (
    '{\n'
    '  // コメントは保たれる\n'
    '  "name": "x",\n'
    '  "postCreateCommand": "sudo npm uninstall -g pnpm yarn && sudo git config --system --add safe.directory ${containerWorkspaceFolder} && sudo chown node node_modules .pnpm-store && sudo npm install -g pnpm@12.24.0 && pnpm install",\n'
    '  "waitFor": "postCreateCommand"\n'
    '}\n'
)

SEQ = 'sudo npm install -g corepack@latest && sudo corepack enable && corepack install'


class TransformDockerfileTest(unittest.TestCase):
    def test_pilot_shape(self):
        out, reason = rc.transform_dockerfile(DOCKERFILE, '12.24.0')
        self.assertIsNone(reason)
        self.assertEqual(out, DOCKERFILE_EXPECTED)

    def test_non_alpine_base_has_no_alpine_suffix(self):
        src = DOCKERFILE.replace('node:26-alpine', 'node:26')
        out, reason = rc.transform_dockerfile(src, '12.24.0')
        self.assertIsNone(reason)
        self.assertTrue(out.startswith('FROM ghcr.io/pnpm/pnpm:12.24.0 AS pnpm\n\nFROM node:26\n'))

    def test_from_with_as_and_platform_flag(self):
        src = DOCKERFILE.replace('FROM node:26-alpine', 'FROM --platform=linux/amd64 node:26-alpine AS runner')
        out, reason = rc.transform_dockerfile(src, '12.24.0')
        self.assertIsNone(reason)
        self.assertTrue(out.startswith('FROM ghcr.io/pnpm/pnpm:12.24.0-alpine AS pnpm\n\nFROM --platform=linux/amd64'))

    def test_platform_flag_with_non_alpine_image(self):
        # フラグの値に alpine を含んでいてもイメージ名で判定する
        src = DOCKERFILE.replace('FROM node:26-alpine', 'FROM --platform=alpine-x node:26')
        out, reason = rc.transform_dockerfile(src, '12.24.0')
        self.assertIsNone(reason)
        self.assertTrue(out.startswith('FROM ghcr.io/pnpm/pnpm:12.24.0 AS pnpm\n'))

    def test_arg_before_from_is_kept_above_pnpm_stage(self):
        src = 'ARG X=1\n' + DOCKERFILE
        out, reason = rc.transform_dockerfile(src, '12.24.0')
        self.assertIsNone(reason)
        self.assertTrue(out.startswith('ARG X=1\nFROM ghcr.io/pnpm/pnpm:12.24.0-alpine AS pnpm\n\nFROM node:26-alpine\n'))

    def test_crlf_is_preserved(self):
        src = DOCKERFILE.replace('\n', '\r\n')
        out, reason = rc.transform_dockerfile(src, '12.24.0')
        self.assertIsNone(reason)
        self.assertEqual(out, DOCKERFILE_EXPECTED.replace('\n', '\r\n'))

    def test_multi_stage_is_skipped(self):
        src = DOCKERFILE + '\nFROM node:26-alpine AS runner\n'
        out, reason = rc.transform_dockerfile(src, '12.24.0')
        self.assertIsNone(out)
        self.assertEqual(reason, rc.REASON_MULTI_STAGE)

    def test_variant_is_skipped(self):
        src = DOCKERFILE.replace('npm install -g corepack@latest', 'npm install -g corepack@0.30.0')
        out, reason = rc.transform_dockerfile(src, '12.24.0')
        self.assertIsNone(out)
        self.assertEqual(reason, rc.REASON_DOCKERFILE_PATTERN)

    def test_pair_appearing_twice_is_skipped(self):
        pair = '  npm install -g corepack@latest && \\\n  corepack enable\n'
        src = DOCKERFILE + '\nRUN true && \\\n' + pair
        out, reason = rc.transform_dockerfile(src, '12.24.0')
        self.assertIsNone(out)
        self.assertEqual(reason, rc.REASON_DOCKERFILE_PATTERN)

    def test_extra_corepack_line_is_skipped(self):
        src = DOCKERFILE + '\nRUN corepack prepare pnpm@latest --activate\n'
        out, reason = rc.transform_dockerfile(src, '12.24.0')
        self.assertIsNone(out)
        self.assertEqual(reason, rc.REASON_DOCKERFILE_PATTERN)

    def test_no_from_line_is_skipped(self):
        src = DOCKERFILE.replace('FROM node:26-alpine\n', '')
        out, reason = rc.transform_dockerfile(src, '12.24.0')
        self.assertIsNone(out)
        self.assertEqual(reason, rc.REASON_NO_FROM)

    def test_reapplying_output_is_noop(self):
        out, _ = rc.transform_dockerfile(DOCKERFILE, '12.24.0')
        self.assertNotIn('corepack', out)


class TransformDevcontainerTest(unittest.TestCase):
    def test_pilot_shape(self):
        out, reason = rc.transform_devcontainer(DEVCONTAINER, '12.24.0')
        self.assertIsNone(reason)
        self.assertEqual(out, DEVCONTAINER_EXPECTED)

    def test_without_safe_directory(self):
        src = DEVCONTAINER.replace(
            'sudo git config --system --add safe.directory ${containerWorkspaceFolder} && ', '')
        expected = DEVCONTAINER_EXPECTED.replace(
            'sudo git config --system --add safe.directory ${containerWorkspaceFolder} && ', '')
        out, reason = rc.transform_devcontainer(src, '12.24.0')
        self.assertIsNone(reason)
        self.assertEqual(out, expected)

    def test_per_subdirectory_variant(self):
        src = DEVCONTAINER.replace(
            '&& pnpm install"',
            '&& pnpm install && cd a && corepack install && pnpm install && cd ../b && corepack install && pnpm install"')
        out, reason = rc.transform_devcontainer(src, '12.24.0')
        self.assertIsNone(reason)
        self.assertNotIn('corepack', out)
        self.assertIn('cd a && pnpm install && cd ../b && pnpm install"', out)

    def test_sequence_missing_is_skipped(self):
        src = DEVCONTAINER.replace(SEQ, 'sudo corepack enable')
        out, reason = rc.transform_devcontainer(src, '12.24.0')
        self.assertIsNone(out)
        self.assertEqual(reason, rc.REASON_DEVCONTAINER_SEQUENCE)

    def test_sequence_twice_is_skipped(self):
        src = DEVCONTAINER.replace('"waitFor"', '"x": "%s", "waitFor"' % SEQ)
        out, reason = rc.transform_devcontainer(src, '12.24.0')
        self.assertIsNone(out)
        self.assertEqual(reason, rc.REASON_DEVCONTAINER_SEQUENCE)

    def test_remaining_corepack_is_skipped(self):
        src = DEVCONTAINER.replace('"waitFor"', '"x": "corepack prepare", "waitFor"')
        out, reason = rc.transform_devcontainer(src, '12.24.0')
        self.assertIsNone(out)
        self.assertEqual(reason, rc.REASON_COREPACK_REMAINS)

    def test_output_has_no_corepack(self):
        out, _ = rc.transform_devcontainer(DEVCONTAINER, '12.24.0')
        self.assertNotIn('corepack', out)


class ParsePnpmVersionTest(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(rc.parse_pnpm_version('{"packageManager": "pnpm@12.24.0"}'), '12.24.0')

    def test_hash_is_dropped(self):
        self.assertEqual(
            rc.parse_pnpm_version('{"packageManager": "pnpm@12.24.0+sha512.abc"}'), '12.24.0')

    def test_prerelease(self):
        self.assertEqual(
            rc.parse_pnpm_version('{"packageManager": "pnpm@10.0.0-beta.1"}'), '10.0.0-beta.1')

    def test_other_manager(self):
        self.assertIsNone(rc.parse_pnpm_version('{"packageManager": "yarn@4.0.0"}'))

    def test_missing(self):
        self.assertIsNone(rc.parse_pnpm_version('{}'))

    def test_broken_json(self):
        self.assertIsNone(rc.parse_pnpm_version('{'))


def write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='') as f:
        f.write(text)


def read(root, rel):
    with open(os.path.join(root, rel), encoding='utf-8', newline='') as f:
        return f.read()


PACKAGE_JSON = '{"packageManager": "pnpm@12.24.0+sha512.abc"}'


class RunTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def statuses(self, results):
        return {r.path: r.status for r in results}

    def test_applies_and_is_idempotent(self):
        write(self.root, 'package.json', PACKAGE_JSON)
        write(self.root, 'Dockerfile', DOCKERFILE)
        write(self.root, '.devcontainer/devcontainer.json', DEVCONTAINER)
        write(self.root, '.devcontainer/Dockerfile', 'FROM node:26\n')
        results = rc.run(self.root, dry_run=False)
        self.assertEqual(self.statuses(results), {
            'Dockerfile': 'changed',
            '.devcontainer/devcontainer.json': 'changed',
            '.devcontainer/Dockerfile': 'unchanged (no corepack)',
        })
        self.assertEqual(read(self.root, 'Dockerfile'), DOCKERFILE_EXPECTED)
        self.assertEqual(read(self.root, '.devcontainer/devcontainer.json'), DEVCONTAINER_EXPECTED)
        # 再実行しても差分は出ない
        again = rc.run(self.root, dry_run=False)
        self.assertEqual(set(self.statuses(again).values()), {'unchanged (no corepack)'})
        self.assertEqual(read(self.root, 'Dockerfile'), DOCKERFILE_EXPECTED)

    def test_dry_run_does_not_write(self):
        write(self.root, 'package.json', PACKAGE_JSON)
        write(self.root, 'Dockerfile', DOCKERFILE)
        results = rc.run(self.root, dry_run=True)
        self.assertEqual(self.statuses(results), {'Dockerfile': 'changed'})
        self.assertEqual(read(self.root, 'Dockerfile'), DOCKERFILE)

    def test_skip_when_version_unavailable(self):
        for name, package in (
            ('no package.json', None),
            ('no packageManager', '{}'),
            ('not pnpm', '{"packageManager": "yarn@4.0.0"}'),
            ('broken json', '{'),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as root:
                if package is not None:
                    write(root, 'package.json', package)
                write(root, 'Dockerfile', DOCKERFILE)
                write(root, '.devcontainer/Dockerfile', 'FROM node:26\n')
                results = rc.run(root, dry_run=False)
                self.assertEqual(self.statuses(results), {
                    'Dockerfile': 'skipped',
                    '.devcontainer/Dockerfile': 'unchanged (no corepack)',
                })
                self.assertEqual(read(root, 'Dockerfile'), DOCKERFILE)

    def test_skipped_file_is_not_modified(self):
        write(self.root, 'package.json', PACKAGE_JSON)
        src = DOCKERFILE + '\nFROM node:26-alpine AS runner\n'
        write(self.root, 'Dockerfile', src)
        results = rc.run(self.root, dry_run=False)
        self.assertEqual(self.statuses(results), {'Dockerfile': 'skipped'})
        self.assertEqual(results[0].reason, rc.REASON_MULTI_STAGE)
        self.assertEqual(read(self.root, 'Dockerfile'), src)

    def test_symlink_is_skipped_and_link_target_is_not_modified(self):
        with tempfile.TemporaryDirectory() as outside:
            write(outside, 'Dockerfile', DOCKERFILE)
            write(self.root, 'package.json', PACKAGE_JSON)
            os.symlink(os.path.join(outside, 'Dockerfile'), os.path.join(self.root, 'Dockerfile'))
            results = rc.run(self.root, dry_run=False)
            self.assertEqual(self.statuses(results), {'Dockerfile': 'skipped'})
            self.assertEqual(results[0].reason, rc.REASON_SYMLINK)
            self.assertEqual(read(outside, 'Dockerfile'), DOCKERFILE)

    def test_dangling_symlink_is_skipped(self):
        write(self.root, 'package.json', PACKAGE_JSON)
        os.symlink(os.path.join(self.root, 'missing'), os.path.join(self.root, 'Dockerfile'))
        results = rc.run(self.root, dry_run=False)
        self.assertEqual(self.statuses(results), {'Dockerfile': 'skipped'})

    def test_ignores_git_and_node_modules(self):
        write(self.root, 'package.json', PACKAGE_JSON)
        write(self.root, 'node_modules/x/Dockerfile', DOCKERFILE)
        write(self.root, '.git/Dockerfile', DOCKERFILE)
        self.assertEqual(rc.run(self.root, dry_run=False), [])

    def test_main_rejects_missing_directory(self):
        self.assertEqual(rc.main([os.path.join(self.root, 'nope')]), 2)

    def test_main_success_exit_code_even_with_skips(self):
        write(self.root, 'Dockerfile', DOCKERFILE)  # package.json なし → skipped
        self.assertEqual(rc.main([self.root]), 0)


if __name__ == '__main__':
    unittest.main()
