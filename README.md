# OCR AI Tool

## 概要

画像から請求書などの情報を抽出・検証し、CSVやExcelへ出力するWebアプリケーションです。本番版はReact、FastAPI、Gemini API、Neon PostgreSQL、Cloudflare R2を使用しています。

OCRとAIによる書類解析、勘定科目の自動提案、解析履歴・原本の保存に対応しています。PDFもアップロードできますが、対応の整備・検証は今後の課題です。

複数の請求書フォーマットに対応し、OCRによるデータ入力作業の効率化と、入力内容の確認作業の自動化を目指して開発しています。

---

## 開発目的

クラウドワークスや求人情報を見ている中で、データ入力や書類の転記作業など、手作業で行われている業務が多くあることに気付きました。

Python学習を進める中で、学んだ知識を実際の業務でどのように活用できるのかを考え、PythonとOCR技術を利用して、画像から必要な情報を取得し、Excelで利用できるデータへ変換する仕組みを開発しました。

単なるOCR処理だけではなく、実際の業務利用を想定し、Webアプリ化、認証、データベース保存、解析履歴管理まで段階的に機能を拡張しています。

---

## 主な機能

### 書類解析・履歴管理

* 画像ファイル（PNG / JPG / JPEG、HEIC / HEIF）の読み込みとスマートフォンからの撮影・アップロード
* OCRとGemini APIによる書類分類・項目抽出、金額チェック、勘定科目の自動提案
* 解析履歴・原本の保存、内容の編集・削除、原本からの再解析
* 日付・インボイス登録番号・要確認データによる絞り込み、勘定科目別の金額・件数サマリー
* CSV / Excel出力、重複候補とGemini解析失敗時の「要確認」表示

ハイブリッド解析では、OCR・ルールベースの抽出とGeminiによる画像解析を組み合わせます。抽出結果に不足や金額不一致などがある場合や、請求書以外と分類された場合にはAIの抽出結果を反映します。AIのみの解析も選択できます。

フロントエンドから画像を送信する際は、長辺1600px以内のJPEGに変換します（変換に失敗した場合は元のファイルを送信します）。送信されたファイルが原本として保管され、解析時には画像の向き補正とJPEG変換が行われます。PDFはそのまま送信され、AIのみの解析でも利用できますが、対応の整備・検証は今後の課題です。

保存済み一覧の「要確認のみ表示」はCSV / Excel出力にも反映されます。freee / マネーフォワード向けのCSVは簡易テンプレートです。各ソフトでインポートする際に必要なら列名や税区分を合わせてください。解析ログにはOCR、Gemini API、全体の処理時間が記録されます。

### Gemini API設定

Gemini APIのタイムアウトは環境変数 `GEMINI_TIMEOUT_SECONDS` で秒単位に設定できます（デフォルトは90秒、正の数値）。一時的なサーバーエラー（500 / 502 / 503 / 504）は最大2回再試行します。
モデルは `GEMINI_MODEL`（デフォルト `gemini-3.5-flash-lite`）で設定できます。503が再試行後も続く場合は `GEMINI_FALLBACK_MODEL`（デフォルト `gemini-2.5-flash-lite`）を1回使用します。同じモデルを指定した場合は切り替えません。

Render の環境変数に `GEMINI_API_KEY` を設定します。AI処理はOCR処理から分離され、Mockによる連携確認も可能です。

### 配信・認証

Render の Docker イメージは React をビルドし、FastAPI と同一オリジンで配信します。`PORT` は Render に任せてください。フロントエンドの API 接続先はデフォルトで同一オリジンです。別オリジンから接続する場合、現在の FastAPI の CORS 許可先は `http://localhost:5173` のみです。

FastAPI の Basic 認証は `BASIC_AUTH_USERNAME` と `BASIC_AUTH_PASSWORD` を両方設定すると有効になり、画面・アセット・API を保護します。片方でも未設定または空なら無効です。Render では両方を秘密情報として設定し、HTTPS を使用してください。ヘルスチェック `/api/health` は認証不要です。Basic 認証自体はアクセス回数を制限しません。

認証画面が表示されない場合は、アクセスしている URL が対象の Render Web Service であることと、同サービスの Environment に両方の変数が設定され、変更を反映した最新のデプロイが稼働していることを確認してください。起動ログに Basic 認証が無効という警告がある場合は、設定がアプリに渡っていません。変数の値はログに出力されません。

### データベース・原本ストレージ

`DATABASE_URL` が未設定の場合、書類履歴は `/app/data/invoices.db` に、Flask 用 DB は `/app/database.db` に保存されます。`DATABASE_URL` に Neon の接続 URL を設定すると、FastAPI と Flask のデータは PostgreSQL に保存され、必要なテーブルは起動時に作成されます。`postgres://` 形式も使用でき、`sslmode` 未指定時は `require` を付与します。各操作で新しい接続を開き、接続確立の失敗時は1回再試行します。SQLite の既存データは自動移行されません。

原本ファイルは PostgreSQL には保存されません。`R2_ACCOUNT_ID`、`R2_BUCKET_NAME`、`R2_ACCESS_KEY_ID`、`R2_SECRET_ACCESS_KEY` をすべて設定すると Cloudflare R2 に保存され、すべて未設定の場合はローカルの `/app/data/uploads` に保存されます。一部のみ設定した場合はエラーになります。Neon（PostgreSQL）と Cloudflare R2 を併用することで、Render の再デプロイ後も履歴データと原本画像の両方を保持できます。ローカルに保存した原本を再デプロイ後も保持するには永続ディスクなどが必要です。原本が失われると、履歴の表示はできても原本の表示・再解析はできません。

PostgreSQL の統合テストは、専用のテスト DB の URL を `TEST_POSTGRES_URL` に設定し、`python -m pytest -q tests/test_db_backend.py` で実行できます。テストは一時スキーマを作成して削除します。

---

## システム構成

```text
Webブラウザ
     ↓
React（フロントエンド）
     ↓
FastAPI（APIサーバー）
     ├─ OCR・書類解析 ─ Gemini API
     ├─ 履歴データ ─ Neon PostgreSQL
     └─ 原本画像 ─ Cloudflare R2
```

ReactとFastAPIはDockerイメージにまとめてRenderへデプロイします。

---

## 処理フロー

```text
画像の撮影・アップロード
        ↓
React：画像を長辺1600px以内のJPEGに変換して送信
        ↓
FastAPI：画像の向き補正・JPEG変換
        ↓
書類解析
  ├─ ハイブリッド：OCR・ルールベース抽出とGemini API
  └─ AIのみ：Gemini API
        ↓
書類分類・項目抽出・勘定科目提案・金額チェック
        ↓
原本をローカルまたはCloudflare R2に保存
        ↓
解析履歴をSQLiteまたはNeon PostgreSQLに保存
        ↓
結果・履歴の確認、必要に応じてCSV / Excel出力
```

画像の変換に失敗した場合、Reactは元のファイルを送信します。保存される原本は、フロントエンドから送信されたファイルです。

Gemini解析に失敗してもルールベースの抽出結果がある場合は「要確認」として返します。両方の抽出に失敗した場合はエラーを返します。

---

## 公開Webアプリ

RenderへデプロイしたWebアプリケーションを公開しています。

[OCR AI Tool](https://ocr-ai-tool.onrender.com)

### デモ用ログイン情報

* ユーザー名：demo
* パスワード：demo1234

※ 本番環境では、履歴データをNeon、原本画像をCloudflare R2に保存しています。

本番版のスクリーンショットは今後追加予定です。現在は公開Webアプリおよびデモ環境で確認できます。

Gemini APIによる解析・勘定科目の自動提案、iPhone実機からの撮影・アップロード、NeonとCloudflare R2による履歴・原本の永続化の動作を確認済みです。

---

## 使用技術

| 技術 | 用途 |
| --- | --- |
| Python | メイン開発言語 |
| FastAPI | 本番WebアプリのAPIサーバー |
| React | 本番Webアプリのフロントエンド |
| Gemini API | AIによる書類解析・抽出 |
| PostgreSQL（Neon） | 本番環境のデータベース |
| Cloudflare R2 | 本番環境の原本画像ストレージ |
| Docker / Render | コンテナ化・本番デプロイ |
| Tesseract OCR / pytesseract | OCR文字認識 |
| pandas / openpyxl | データ処理・Excel出力 |
| Pillow | 画像処理 |
| SQLite | ローカル環境のデータベース |
| JSON | OCR補正辞書・設定管理 |
| Git / GitHub | ソースコード管理 |
| Flask | 開発初期・旧版Webアプリ |
| Werkzeug / Gunicorn | Flask版のパスワードハッシュ化・WSGIサーバー |
| Streamlit | 開発初期のGUI |

---

## 工夫した点

### 1. ハイブリッド解析

OCR補正辞書やレイアウト別のルールベース解析に、Gemini APIによる画像解析を組み合わせました。明細金額と合計金額を比較し、不一致を確認できるようにしています。

### 2. AI連携の安定性

AI処理をOCR処理から分離し、Mockによる連携確認にも対応しています。Gemini APIの一時的なサーバーエラーは再試行し、503エラーが続く場合は設定されたフォールバックモデルへ自動的に切り替えます。

### 3. 保存先の切り替え

環境変数により、ローカル環境のSQLite・ローカルファイル保存と、本番環境のNeon PostgreSQL・Cloudflare R2を切り替えられます。

### 4. スマートフォン対応

スマートフォンから撮影・アップロードでき、送信前にクライアント側で画像を長辺1600px以内のJPEGに変換することで、通信量の削減を図っています。変換に失敗した場合は元のファイルを送信します。

### 5. 業務利用を想定した機能

FastAPI版のBasic認証、履歴管理、勘定科目の自動提案、CSV / Excel出力など、継続的な業務利用を意識した機能を実装しました。

---

## 開発ロードマップ

### Lv1：OCR基本機能

* [ ] PDF対応の整備・検証
* [x] 画像読み込み
* [x] OCRによる文字抽出
* [x] Excel自動出力

### Lv2：請求書OCR機能

* [x] 請求書読み取り
* [x] 項目別データ整理
* [x] Excelフォーマットへの自動入力
* [x] OCR文字補正
* [x] 金額チェック機能
* [x] OCR補正辞書による文字修正
* [x] 商品名補正辞書対応
* [x] 複数請求書処理
* [x] OCR金額異常候補検出

### Lv3：レイアウト解析・Webアプリ化

* [x] レイアウト判定基盤作成
* [x] OCR結果から特徴量抽出
* [x] レイアウトパターンJSON管理
* [x] スコアリングによるレイアウト判定
* [x] A / B / C形式ごとの抽出処理
* [x] 複数形式の請求書を自動処理
* [x] StreamlitによるGUI操作
* [x] 複数ファイル一括解析
* [x] Excelダウンロード機能
* [x] FlaskによるWebアプリ化
* [x] ユーザー認証
* [x] パスワードハッシュ化
* [x] SQLiteデータベース導入
* [x] 解析履歴保存
* [x] 履歴詳細表示
* [x] 請求書明細保存・表示
* [x] 解析履歴削除

### Lv4：AI・モバイル対応・ユーザー管理対応

* [x] AIによる書類レイアウト認識（Geminiによる書類分類・画像からの項目抽出）
* [x] AIによる項目判定（発行元・日付・金額・明細などを抽出）
* [x] 自動データ振り分け（勘定科目の自動提案）
* [x] LLMによるOCR補正（画像からの再抽出による一部項目の補完・置換）
* [x] スマートフォンからの請求書撮影・アップロード（実機確認済み）
* [x] 未知フォーマットへの対応（固定フォーマットに依存しないAI解析）
* [ ] ユーザー権限・管理者機能の追加

Geminiは画像から書類を分類・解析しますが、レイアウトをA / B / Cなどに判定する機能や、OCRテキスト自体を直接補正する機能ではありません。ハイブリッド解析では、ルールベースの抽出結果に不足や金額不一致などがある場合や、請求書以外と分類された場合にAIの抽出結果を反映します。

---

<details>

<summary>開発初期の Flask 版（ルールベースOCR・構成図・画面キャプチャ）を見る</summary>

### 処理フロー

```text
請求書画像（PNG / JPG / JPEG）
        ↓
       OCR
        ↓
 OCR文字補正
        ↓
   特徴量抽出
        ↓
 レイアウト判定
   (A / B / C)
        ↓
 形式別データ抽出
        ↓
   金額検証
        ↓
 SQLiteへ保存
        ↓
 Excel出力
```

### システム構成

```text
Webブラウザ
     ↓
   Flask
     ↓
┌───────────────┐
│ OCR解析処理     │
│ レイアウト判定  │
│ 金額検証        │
└───────────────┘
     ↓
   SQLite
     ↓
解析履歴・明細
     ↓
 Excel出力
```

### 動作確認済み（Flask版・ルールベースOCR）
4つのサンプル請求書で動作確認しています。

| ファイル                      | 判定 | 内容          |
| ------------------------- | -- | ----------- |
| invoice1.png              | A  | 基本形式請求書     |
| invoice2.png              | B  | 明細・税情報付き請求書 |
| invoice3.png              | C  | 別レイアウト請求書   |
| invoice4_test_company.png | C  | 別会社フォーマット   |

#### 確認項目

* 会社名抽出
* 請求日抽出
* 合計金額抽出
* 商品明細抽出
* 金額チェック
* SQLite保存
* 解析履歴表示
* 履歴詳細表示
* 履歴削除
* Excel出力

---

### 出力例（Flask版・ルールベースOCR）

#### 請求書情報

| 書類タイプ         | 会社名         | 請求日        |  合計金額 | 金額チェック |
| ------------- | ----------- | ---------- | ----: | ------ |
| 請求書（Layout A） | 株式会社ABC     | 2026年7月24日 | 55000 | OK     |
| 請求書（Layout B） | 株式会社XYZ     | 2026年7月28日 | 36500 | OK     |
| 請求書（Layout C） | サンプル商事株式会社 | 2026年7月30日 | 22500 | NG |

※ 金額チェックNGは、OCR誤認識や抽出結果の差異を検出し、確認が必要なデータとして表示しています。

#### 明細

| 商品名 | 金額  |
| ----- | ----: |
| 商品A  | 50000 | 
| 消費税 |  5000 |

---

### Webアプリ画面（Flask版）

以下はFlask版の画面です。

#### ログイン

認証を有効にすると、ログインしたユーザーのみ請求書解析・履歴確認を行える構成にしています。

![ログイン画面](docs/images/login.png)


#### 請求書解析

請求書ファイルをアップロードし、OCR・請求書情報の抽出・金額チェックを実行します。
![請求書解析画面](docs/images/index.png)


#### 解析結果

OCRによる請求書情報の抽出、明細表示、金額チェックを行います。
![解析結果画面1](docs/images/analysis_result1.png)![解析結果画面2](docs/images/analysis_result2.png)


#### 解析履歴
過去に解析した請求書を一覧で確認できます。

![解析履歴画面](docs/images/history.png)


#### 履歴詳細
請求書情報や請求書明細を確認できます。

![履歴詳細画面1](docs/images/history_detail1.png)![履歴詳細画面2](docs/images/history_detail2.png)

### セキュリティ

Flask版のユーザー認証にはセッション機能を使用しています。

パスワードは平文では保存せず、Werkzeugのパスワードハッシュ機能を利用してハッシュ化してデータベースへ保存しています。

また、解析履歴や履歴詳細の取得時にはログインユーザーのIDを確認し、ユーザー自身のデータのみ参照できるようにしています。

Flask版のログイン・ログアウトUIと認証はローカル利用では既定で無効です。クラウド環境で有効にする場合は環境変数 `AUTH_ENABLED=true` を設定してください。

### ローカル実行方法

```bash
python app.py
```

ブラウザから `http://127.0.0.1:5000/` にアクセスし、請求書ファイルをアップロードして解析を実行できます。認証を有効にした場合はログインが必要です。

</details>

---

## ディレクトリ構成

```text
ocr-ai-tool
│
├── api.py                    # FastAPI本体
├── app.py                    # Flask版
├── database.py               # Flask版のデータベース
├── db_backend.py             # SQLite / PostgreSQL接続
├── document_db.py            # 書類履歴の保存
├── original_storage.py       # 原本ファイルの保存
├── schemas.py                # APIのデータ定義
├── create_sample.py
├── Dockerfile                # 本番用イメージ
├── README.md
├── requirements.txt
├── LICENSE
│
├── data
│   ├── invoice_patterns.json
│   └── layout_patterns.json
│
├── docs
│   ├── ai_development_log.md
│   └── images
│       ├── login.png
│       ├── index.png
│       ├── analysis_result1.png
│       ├── analysis_result2.png
│       ├── history.png
│       ├── history_detail1.png
│       └── history_detail2.png
│
├── frontend                  # React版フロントエンド
│   ├── index.html
│   ├── package.json
│   ├── package-lock.json
│   ├── vite.config.ts
│   ├── tsconfig.json
│   ├── tsconfig.app.json
│   ├── tsconfig.node.json
│   ├── postcss.config.js
│   ├── tailwind.config.js
│   ├── src
│   │   ├── App.tsx
│   │   ├── main.tsx
│   │   ├── prepareImageForUpload.ts
│   │   ├── styles.css
│   │   ├── vite-env.d.ts
│   │   └── types
│   │       └── invoice.ts
│   └── tests
│       └── prepareImageForUpload.test.mjs
│
├── images                    # サンプル画像
│
├── sample_data
│   ├── images
│   └── pdf
│
├── scripts
│   └── generate_test_documents.py
│
├── templates
│   ├── index.html
│   ├── login.html
│   ├── history.html
│   └── history_detail.html
│
├── static
│   └── style.css
│
├── tests                     # バックエンドのテスト
│   ├── test_api_image_normalization.py
│   ├── test_basic_auth.py
│   ├── test_db_backend.py
│   ├── test_frontend_routing.py
│   └── test_gemini_timeout.py
│
└── src                       # OCR・解析処理
    ├── main.py
    ├── ai_provider.py
    ├── ai_mock_provider.py
    ├── ai_gemini_provider.py
    ├── ai_openai_provider.py
    ├── ai_service.py
    ├── ai_config.py
    ├── loader.py
    ├── ocr.py
    ├── pdf.py
    ├── pdf_converter.py
    ├── cleaner.py
    ├── detail_cleaner.py
    │
    ├── extractor_a.py
    ├── extractor_b.py
    ├── extractor_c.py
    ├── invoice_parser_utils.py
    │
    ├── validator.py
    ├── amount_cleaner.py
    ├── excel.py
    │
    ├── layout_detector.py
    ├── feature_extractor.py
    ├── layout_analyzer.py
    │
    └── ocr_dict
        ├── common.json
        ├── invoice.json
        ├── product.json
        ├── amount.json
        └── ocr_corrections.json
```

---

## 今後の改善予定

### 機能拡張・UI改善

- PDFファイルのアップロード・解析対応の整備と検証
- 本番版（FastAPI + React）のスクリーンショット追加
- ユーザー権限・管理者機能の追加
- 画像アップロード時のリサイズ設定の最適化（ストレージ容量・通信量の削減）

### OCR・AI解析の精度向上

- 実行環境や画像に応じた前処理方法の検討・OCR認識精度の検証
- 補正辞書の拡充と商品名・金額補正ルールの強化
- Gemini APIによる書類分類・項目抽出・勘定科目提案の精度向上
- OCRテキストを直接補正する仕組みの検討と多様な書類形式での検証

### 運用・セキュリティ強化

- レート制限・アクセス制御の強化（限定デモから一般公開を見据えた対策）
- 構造化ログ・監視体制の整備
- Gemini APIの利用状況・エラーの監視
- NeonとCloudflare R2のバックアップ・復旧手順の整備

---

## 学習・開発目的

Pythonによる業務自動化と、実務を想定したWebアプリケーション開発スキルの習得を目的として開発しています。

OCRによる文字認識だけでなく、

- Pythonによるデータ処理・自動検証
- FastAPI / FlaskによるWebアプリケーション・API開発
- Reactによるフロントエンド開発（スマートフォン撮影対応）
- Gemini APIを活用したハイブリッド書類解析・勘定科目提案
- SQLite / PostgreSQL（Neon）によるデータベース設計・永続化
- Cloudflare R2によるオブジェクトストレージ連携
- ユーザー認証・パスワードハッシュ化・Basic認証
- Dockerによるコンテナ化とRenderへの本番デプロイ
- Git / GitHubを利用した開発管理
- JSONを利用した設定・辞書管理と可読性を意識したコード設計

など、実際の業務システム開発・運用を意識して段階的に機能を追加しています。
