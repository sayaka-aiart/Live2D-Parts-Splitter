# Live2D Parts Separation & PSD Studio

Gemini API（`gemini-4-neon` + `gemini-nano-banana-3`）を活用して、立ち絵イラストを高稼働 Live2D 向けにパーツ分けし、**日本語レイヤー名・ブレンドモード（通常 / 乗算 / 加算 / スクリーン）付きの `.psd` ファイル** として書き出せるローカル GUI ツール＆プロンプト集です。

## 主な機能
- **Aポーズ変換**：元絵の画風・表情・衣装デザインを維持したまま Live2D 用の正面 A ポーズへ変換（元ポーズの自動バックアップ＆復元対応）
- **AI自動設計（`gemini-4-neon`）**：任意の立ち絵から前後分割・目/口/髪細分化・乗算影・X回転回り込みパーツ（耳・裏地など）を含む 40〜70 層の構成を自動設計
- **高解像度・スマート節約生成（`gemini-nano-banana-3`）**：`元サイズ / 2K / 4K / 8K` 対応。小さいパーツや影は自動で `1K` 生成にして API コストと時間を節約
- **選択パーツのさらなる細分化**：すでに生成したパーツ画像から直接子パーツを分割生成（親レイヤーは非表示で非破壊保持）
- **高速プレビュー & PSD書き出し**：メモリキャッシュ＋バウンディングボックス合成による高速プレビュー、位置/拡大率微調整、ワンクリック `.psd` 書き出し

## クイックスタート (Windows)

### 必要環境
- Python 3.10+ (`pillow`, `numpy`, `opencv-python`, `requests`)
  - GUI ツール（`gui_server.py`）は REST API 直接呼び出しのため `google-genai` の追加インストールは不要です。

### 起動方法
1. `start_gui.bat` をダブルクリック（または `python gui_server.py`）
2. ブラウザで `http://127.0.0.1:8765` が自動で開きます
3. 画面上部の入力欄に Google AI Studio の Gemini API キーを入力して利用します（APIキーはブラウザの `localStorage` のみに保存され、Git 管理対象には含まれません）

## ファイル構成
- `gui_server.py` — ローカル Web サーバー・Gemini REST API 連携
- `psd_exporter.py` — デスピル透過・乗算影/加算光変換・Photoshop/Live2D 互換 PSD ライター
- `gui/index.html` — Web GUI フロントエンド
- `start_gui.bat` — Windows ワンクリック起動バッチ
- `install_sdk.bat` — 必要ライブラリ導入用バッチ
- `generate_with_api.py` — CLI バッチ実行スクリプト（`google-genai` SDK 版）
- `live2d_prompts.md` — 汎用・高稼働 Live2D パーツ分けプロンプト完全ガイド
