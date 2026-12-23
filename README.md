# manga-adfree-proxy

soraraw.org / mangarawad.mobi を広告なし・同一タブ遷移で読むためのローカルプロキシ。

広告スクリプト・ポップアンダー・外部ドメインへの遷移を、HTML を中継する時点で剥がします。

## 仕組み

- 同一ホスト以外の `<script>` / `<iframe>` を全部除去（未知の広告網も自動で無効化）
- `window.open` を `location.assign` に上書き → ポップアンダーが開かない
- 全リンクに `target="_self"` を強制、`<base target="_self">` も挿入
- リンクと画像をローカル経由に書き換え、本家ドメインへ逃がさない
- 空になった広告枠を CSS で非表示

## 使い方

```bash
pip install -r requirements.txt
python mangaraw_clean.py
