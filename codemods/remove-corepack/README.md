# remove-corepack

Dockerfile と devcontainer.json から corepack を取り除き、pnpm 公式イメージ (`ghcr.io/pnpm/pnpm`) から pnpm を導入する形へ変換する codemod。Python 3 の標準ライブラリだけで動く。

## 使い方

```bash
python3 codemods/remove-corepack/remove_corepack.py [--dry-run] <対象リポジトリのディレクトリ>
```

- `--dry-run`: 書き換えず、結果の一覧だけを出す。
- 対象リポジトリ直下の `package.json` の `packageManager` (`pnpm@<version>`、`+sha512...` は除く) をバージョンとして使う。
- 終了コードは、正常終了が 0 (変換できないファイルがあっても 0)、引数不正が 2。

## 結果の見方

ファイルごとに 1 行を出力する。

| 先頭 | 意味 |
| --- | --- |
| `changed` | 変換した (`--dry-run` では変換する予定) |
| `unchanged (no corepack)` | `corepack` を含まないため対象外 (該当なし) |
| `skipped` | `corepack` を含むが、完全一致しないため変換しなかった。理由が括弧内に出る |

## 変換ルール

完全に一致するファイルだけを変換する。

### Dockerfile (ファイル名が `Dockerfile`、`Dockerfile.*`、`*.Dockerfile`)

次をすべて満たす単一ステージの Dockerfile を変換する。

- `FROM` 行がちょうど 1 つ。
- 次の 2 行が連続して 1 回だけあり、直前の行が ` && \` で終わる。ほかに `corepack` を含む行はない。

  ```
    npm install -g corepack@latest && \
    corepack enable
  ```

変換内容は次のとおり。

1. `FROM` 行の直前に `FROM ghcr.io/pnpm/pnpm:<version>-alpine AS pnpm` を追加する (ベースイメージ名に `alpine` を含まなければ `-alpine` なし)。
2. corepack の 2 行を削除し、直前の行末の ` && \` を除く。
3. その `RUN` ブロックの直後に次の 2 行を追加する。

   ```
   COPY --from=pnpm /opt/pnpm /opt/pnpm
   RUN ln -s /opt/pnpm/pnpm /usr/local/bin/pnpm
   ```

multi-stage の Dockerfile は対象外 (`skipped`)。

### devcontainer.json (`.devcontainer/devcontainer.json`、`.devcontainer.json`、`.devcontainer/*/devcontainer.json`)

JSON としては解釈せず文字列置換する (コメントや整形は保たれる)。

1. `sudo npm install -g corepack@latest && sudo corepack enable && corepack install` がちょうど 1 回あるとき、`sudo npm install -g pnpm@<version>` に置き換える。
2. 残りの `corepack install && ` を取り除く。
3. 置換後に `corepack` が残る場合は変換しない (`skipped`)。
