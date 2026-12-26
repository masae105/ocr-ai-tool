import { useEffect, useRef, useState } from "react";
import type { ChangeEvent, DragEvent } from "react";
import type {
  DocumentListResponse,
  InvoiceRecordSchema,
  ValidateResponse,
} from "./types/invoice";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "";
const ACCOUNT_TITLES = [
  "消耗品費",
  "旅費交通費",
  "通信費",
  "外注費",
  "支払手数料",
  "広告宣伝費",
  "会議費",
  "接待交際費",
  "交際費",
  "地代家賃",
  "水道光熱費",
  "新聞図書費",
  "研修費",
  "修繕費",
  "雑費",
  "仕入高",
  "租税公課",
  "保険料",
  "荷造運賃",
  "車両費",
  "その他",
];
const MAX_UPLOAD_IMAGE_BYTES = 4 * 1024 * 1024;
const MAX_UPLOAD_IMAGE_DIMENSION = 2560;

type QueueStatus = "waiting" | "processing" | "complete" | "error";
type AnalysisMode = "hybrid" | "ai_only";
type WorkspaceView = "workspace" | "history";
type InvoiceNumberFilter = "all" | "with_number" | "without_number";

interface QueuedDocument {
  id: string;
  file: File;
  status: QueueStatus;
  record: InvoiceRecordSchema | null;
  error: string;
  validationErrors: string[];
}

interface QueueJob {
  id: string;
  file: File;
  analysisMode: AnalysisMode;
}

let nextDocumentId = 0;

function getCompletedDocuments(
  documents: QueuedDocument[],
): Array<{ filename: string; record: InvoiceRecordSchema }> {
  return documents.flatMap((document) =>
    document.status === "complete" && document.record
      ? [{ filename: document.file.name, record: document.record }]
      : [],
  );
}

function csvCell(value: string | number): string {
  const text = String(value);
  const safeText = /^[\s]*[=+\-@]/.test(text) ? `'${text}` : text;
  return `"${safeText.replace(/"/g, '""')}"`;
}

function downloadCsv(filename: string, rows: Array<Array<string | number>>) {
  const csv = rows.map((row) => row.map(csvCell).join(",")).join("\r\n");
  const url = URL.createObjectURL(
    new Blob([`\uFEFF${csv}`], { type: "text/csv;charset=utf-8" }),
  );
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

function hasInvoiceNumber(record: InvoiceRecordSchema): boolean {
  return Boolean(record.invoice_number?.trim());
}

function matchesInvoiceNumberFilter(
  record: InvoiceRecordSchema,
  filter: InvoiceNumberFilter,
): boolean {
  const hasNumber = hasInvoiceNumber(record);
  return (
    filter === "all" ||
    (filter === "with_number" && hasNumber) ||
    (filter === "without_number" && !hasNumber)
  );
}

function getDocumentTypeLabel(documentType: string): string {
  if (documentType === "receipt" || documentType.includes("レシート")) {
    return "レシート";
  }
  if (documentType === "ryoshusho" || documentType.includes("領収書")) {
    return "領収書";
  }
  if (documentType === "invoice" || documentType.includes("請求書")) {
    return "請求書";
  }
  return "その他";
}

function getQueueStatusLabel(status: QueueStatus): string {
  switch (status) {
    case "waiting":
      return "待機中";
    case "processing":
      return "解析中";
    case "complete":
      return "完了";
    case "error":
      return "エラー";
  }
}

function formatAmount(amount: number): string {
  return new Intl.NumberFormat("ja-JP").format(amount);
}

function formatDateInput(value: Date): string {
  const year = value.getFullYear();
  const month = String(value.getMonth() + 1).padStart(2, "0");
  const day = String(value.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

async function prepareImageForUpload(file: File): Promise<File> {
  if (!file.type.startsWith("image/")) return file;

  const image = await createImageBitmap(file);
  try {
    const longestSide = Math.max(image.width, image.height);
    const isBrowserSupportedType =
      file.type === "image/png" || file.type === "image/jpeg";
    if (
      file.size <= MAX_UPLOAD_IMAGE_BYTES &&
      longestSide <= MAX_UPLOAD_IMAGE_DIMENSION &&
      isBrowserSupportedType
    ) {
      return file;
    }

    const scale = Math.min(1, MAX_UPLOAD_IMAGE_DIMENSION / longestSide);
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(image.width * scale);
    canvas.height = Math.round(image.height * scale);
    const context = canvas.getContext("2d");
    if (!context) {
      throw new Error("画像の圧縮を開始できませんでした。");
    }
    context.drawImage(image, 0, 0, canvas.width, canvas.height);

    const outputType = file.type === "image/png" ? "image/png" : "image/jpeg";
    const blob = await new Promise<Blob>((resolve, reject) => {
      canvas.toBlob(
        (result) => {
          if (result) resolve(result);
          else reject(new Error("画像を圧縮できませんでした。"));
        },
        outputType,
        outputType === "image/jpeg" ? 0.88 : undefined,
      );
    });

    if (
      outputType === "image/png" &&
      blob.size > MAX_UPLOAD_IMAGE_BYTES
    ) {
      const jpegBlob = await new Promise<Blob>((resolve, reject) => {
        canvas.toBlob(
          (result) => {
            if (result) resolve(result);
            else reject(new Error("画像を圧縮できませんでした。"));
          },
          "image/jpeg",
          0.88,
        );
      });
      const jpegName = `${file.name.replace(/\.[^.]+$/, "")}.jpg`;
      return new File([jpegBlob], jpegName, {
        type: "image/jpeg",
        lastModified: file.lastModified,
      });
    }

    const outputName =
      outputType === file.type
        ? file.name
        : `${file.name.replace(/\.[^.]+$/, "")}.jpg`;
    return new File([blob], outputName, {
      type: outputType,
      lastModified: file.lastModified,
    });
  } finally {
    image.close();
  }
}

function App() {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const cameraInputRef = useRef<HTMLInputElement>(null);
  const queueRef = useRef<QueueJob[]>([]);
  const isProcessingQueueRef = useRef(false);
  const [documents, setDocuments] = useState<QueuedDocument[]>([]);
  const [activeView, setActiveView] = useState<WorkspaceView>("workspace");
  const [selectedDocumentId, setSelectedDocumentId] = useState<string | null>(
    null,
  );
  const [historyRecords, setHistoryRecords] = useState<InvoiceRecordSchema[]>([]);
  const [selectedHistoryId, setSelectedHistoryId] = useState<number | null>(
    null,
  );
  const [historyStartDate, setHistoryStartDate] = useState("");
  const [historyEndDate, setHistoryEndDate] = useState("");
  const [invoiceNumberFilter, setInvoiceNumberFilter] =
    useState<InvoiceNumberFilter>("all");
  const [showNeedsReviewOnly, setShowNeedsReviewOnly] = useState(false);
  const [reanalyzingId, setReanalyzingId] = useState<number | null>(null);
  const [historyValidationErrors, setHistoryValidationErrors] = useState<
    string[]
  >([]);
  const [isLoadingHistory, setIsLoadingHistory] = useState(false);
  const [isSavingRecord, setIsSavingRecord] = useState(false);
  const [historyPreviewUrl, setHistoryPreviewUrl] = useState<string | null>(
    null,
  );
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [isQueueRunning, setIsQueueRunning] = useState(false);
  const [isValidating, setIsValidating] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const [analysisMode, setAnalysisMode] = useState<AnalysisMode>("hybrid");
  const [isExportingExcel, setIsExportingExcel] = useState(false);
  const [requestError, setRequestError] = useState("");
  const selectedDocument = documents.find(
    (document) => document.id === selectedDocumentId,
  );
  const filteredHistoryRecords = historyRecords.filter(
    (document) =>
      matchesInvoiceNumberFilter(document, invoiceNumberFilter) &&
      (!showNeedsReviewOnly || document.needs_review),
  );
  const selectedHistoryDocument = filteredHistoryRecords.find(
    (document) => document.id === selectedHistoryId,
  );
  const record =
    activeView === "history"
      ? selectedHistoryDocument ?? null
      : selectedDocument?.record ?? null;
  const sourceFile = selectedDocument?.file ?? null;
  const validationErrors =
    activeView === "history"
      ? historyValidationErrors
      : selectedDocument?.validationErrors ?? [];
  const isSelectedAnalyzing =
    activeView === "workspace" && selectedDocument?.status === "processing";

  useEffect(() => {
    if (!sourceFile) {
      setPreviewUrl(null);
      return;
    }

    const objectUrl = URL.createObjectURL(sourceFile);
    setPreviewUrl(objectUrl);
    return () => URL.revokeObjectURL(objectUrl);
  }, [sourceFile]);

  useEffect(() => {
    if (activeView !== "history" || selectedHistoryId === null) {
      setHistoryPreviewUrl(null);
      return;
    }

    const controller = new AbortController();
    let objectUrl: string | null = null;
    setHistoryPreviewUrl(null);
    fetch(`${API_BASE_URL}/api/documents/${selectedHistoryId}/file`, {
      signal: controller.signal,
    })
      .then((response) => {
        if (!response.ok) {
          throw new Error("保存済みの原本ファイルを取得できませんでした。");
        }
        return response.blob();
      })
      .then((blob) => {
        objectUrl = URL.createObjectURL(blob);
        setHistoryPreviewUrl(objectUrl);
      })
      .catch((error: unknown) => {
        if (error instanceof Error && error.name === "AbortError") return;
        setRequestError(
          error instanceof Error
            ? error.message
            : "保存済みの原本ファイルを取得できませんでした。",
        );
      });

    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [activeView, selectedHistoryId]);

  async function loadHistory(
    startDate: string = historyStartDate,
    endDate: string = historyEndDate,
  ) {
    setIsLoadingHistory(true);
    setRequestError("");
    try {
      const params = new URLSearchParams();
      if (startDate) params.set("start_date", startDate);
      if (endDate) params.set("end_date", endDate);
      const queryString = params.toString();
      const query = queryString ? `?${queryString}` : "";
      const response = await fetch(`${API_BASE_URL}/api/documents${query}`);
      if (!response.ok) {
        const body = (await response.json()) as { detail?: unknown };
        throw new Error(
          typeof body.detail === "string"
            ? body.detail
            : "履歴を取得できませんでした。",
        );
      }

      const result = (await response.json()) as DocumentListResponse;
      setHistoryRecords(result.documents);
      const matchingRecords = result.documents.filter(
        (document) =>
          matchesInvoiceNumberFilter(document, invoiceNumberFilter) &&
          (!showNeedsReviewOnly || document.needs_review),
      );
      setSelectedHistoryId((current) =>
        matchingRecords.some((document) => document.id === current)
          ? current
          : matchingRecords[0]?.id ?? null,
      );
    } catch (error) {
      setRequestError(
        error instanceof Error ? error.message : "履歴を取得できませんでした。",
      );
    } finally {
      setIsLoadingHistory(false);
    }
  }

  function applyHistoryRange(startDate: string, endDate: string) {
    setHistoryStartDate(startDate);
    setHistoryEndDate(endDate);
    void loadHistory(startDate, endDate);
  }

  function changeInvoiceNumberFilter(filter: InvoiceNumberFilter) {
    setInvoiceNumberFilter(filter);
    const matchingRecords = historyRecords.filter((document) =>
      matchesInvoiceNumberFilter(document, filter) &&
      (!showNeedsReviewOnly || document.needs_review),
    );
    setSelectedHistoryId((current) =>
      matchingRecords.some((document) => document.id === current)
        ? current
        : matchingRecords[0]?.id ?? null,
    );
    setHistoryValidationErrors([]);
  }

  function changeNeedsReviewFilter(reviewOnly: boolean) {
    setShowNeedsReviewOnly(reviewOnly);
    const matchingRecords = historyRecords.filter(
      (document) =>
        matchesInvoiceNumberFilter(document, invoiceNumberFilter) &&
        (!reviewOnly || document.needs_review),
    );
    setSelectedHistoryId((current) =>
      matchingRecords.some((document) => document.id === current)
        ? current
        : matchingRecords[0]?.id ?? null,
    );
    setHistoryValidationErrors([]);
  }

  function showCurrentMonth() {
    const now = new Date();
    const firstDay = new Date(now.getFullYear(), now.getMonth(), 1);
    const lastDay = new Date(now.getFullYear(), now.getMonth() + 1, 0);
    applyHistoryRange(formatDateInput(firstDay), formatDateInput(lastDay));
  }

  function showCurrentFiscalYear() {
    const now = new Date();
    const fiscalYear = now.getFullYear() - (now.getMonth() < 3 ? 1 : 0);
    applyHistoryRange(
      `${fiscalYear}-04-01`,
      `${fiscalYear + 1}-03-31`,
    );
  }

  async function analyzeFile(file: File, mode: AnalysisMode) {
    const uploadFile = await prepareImageForUpload(file);
    const formData = new FormData();
    formData.append("file", uploadFile);
    formData.append("analysis_mode", mode);

    const response = await fetch(`${API_BASE_URL}/api/invoices/analyze`, {
      method: "POST",
      body: formData,
    });

    if (!response.ok) {
      const body = (await response.json()) as { detail?: unknown };
      const detail =
        typeof body.detail === "string"
          ? body.detail
          : JSON.stringify(body.detail ?? "解析に失敗しました");
      throw new Error(detail);
    }

    return (await response.json()) as InvoiceRecordSchema;
  }

  async function processQueue() {
    if (isProcessingQueueRef.current) return;
    isProcessingQueueRef.current = true;
    setIsQueueRunning(true);

    try {
      while (queueRef.current.length > 0) {
        const job = queueRef.current.shift();
        if (!job) continue;

        setDocuments((current) =>
          current.map((document) =>
            document.id === job.id
              ? { ...document, status: "processing", error: "" }
              : document,
          ),
        );

        try {
          const result = await analyzeFile(job.file, job.analysisMode);
          setDocuments((current) =>
            current.map((document) =>
              document.id === job.id
                ? {
                    ...document,
                    status: "complete",
                    record: result,
                    error: "",
                    validationErrors: [],
                  }
                : document,
            ),
          );
        } catch (error) {
          setDocuments((current) =>
            current.map((document) =>
              document.id === job.id
                ? {
                    ...document,
                    status: "error",
                    error:
                      error instanceof Error
                        ? error.message
                        : "解析に失敗しました。",
                  }
                : document,
            ),
          );
        }
      }
    } finally {
      isProcessingQueueRef.current = false;
      setIsQueueRunning(false);
      if (queueRef.current.length > 0) {
        void processQueue();
      }
    }
  }

  function handleSelectedFiles(files: File[]) {
    const validFiles: File[] = [];
    const invalidNames: string[] = [];

    for (const file of files) {
      const isPdf =
        file.type === "application/pdf" ||
        file.name.toLowerCase().endsWith(".pdf");
      const isImage =
        file.type.startsWith("image/") || /\.(png|jpe?g)$/i.test(file.name);
      if (isPdf || isImage) validFiles.push(file);
      else invalidNames.push(file.name);
    }

    setRequestError(
      invalidNames.length > 0
        ? `対応形式（PNG、JPG、JPEG、PDF）以外のファイルを除外しました: ${invalidNames.join(", ")}`
        : "",
    );
    if (validFiles.length === 0) return;

    const newDocuments = validFiles.map((file) => ({
      id: `${Date.now()}-${nextDocumentId++}`,
      file,
      status: "waiting" as const,
      record: null,
      error: "",
      validationErrors: [],
    }));

    setDocuments((current) => [...current, ...newDocuments]);
    setSelectedDocumentId((current) => current ?? newDocuments[0].id);
    queueRef.current.push(
      ...newDocuments.map(({ id, file }) => ({
        id,
        file,
        analysisMode,
      })),
    );
    void processQueue();
  }

  function handleFileChange(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.currentTarget.files ?? []);
    event.currentTarget.value = "";
    handleSelectedFiles(files);
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setIsDragging(false);
    handleSelectedFiles(Array.from(event.dataTransfer.files));
  }

  function retryDocument(document: QueuedDocument) {
    setDocuments((current) =>
      current.map((item) =>
        item.id === document.id
          ? {
              ...item,
              status: "waiting",
              error: "",
              validationErrors: [],
            }
          : item,
      ),
    );
    queueRef.current.push({
      id: document.id,
      file: document.file,
      analysisMode,
    });
    void processQueue();
  }

  const exportDocuments =
    activeView === "history"
      ? filteredHistoryRecords.flatMap((record) =>
          record.id === null ? [] : [{ filename: record.filename, record }],
        )
      : getCompletedDocuments(documents);
  const historyTotalAmount = filteredHistoryRecords.reduce(
    (sum, document) => sum + document.total_amount,
    0,
  );
  const accountSummary = Array.from(
    filteredHistoryRecords.reduce(
      (summary, document) => {
        const accountTitle =
          document.suggested_account_title?.trim() || "未設定";
        const current = summary.get(accountTitle) ?? {
          count: 0,
          totalAmount: 0,
        };
        current.count += 1;
        current.totalAmount += document.total_amount;
        summary.set(accountTitle, current);
        return summary;
      },
      new Map<string, { count: number; totalAmount: number }>(),
    ),
  ).sort(
    ([accountA, summaryA], [accountB, summaryB]) =>
      summaryB.totalAmount - summaryA.totalAmount ||
      accountA.localeCompare(accountB, "ja"),
  );

  function exportCsv() {
    const headers = [
      "ファイル名",
      "書類種別",
      "取引日",
      "取引先・店舗名",
      "勘定科目候補",
      "インボイス登録番号",
      "税率ごとの内訳",
      "合計金額",
      "明細件数",
    ];
    const rows = exportDocuments.map(({ filename, record }) => [
      filename,
      getDocumentTypeLabel(record.document_type),
      record.document_date || record.invoice_date,
      record.issuer_name || record.company_name,
      record.suggested_account_title ?? "",
      record.invoice_number ?? "",
      record.tax_rate_breakdown ?? "",
      record.total_amount,
      record.details.length,
    ]);
    downloadCsv("tax_documents.csv", [headers, ...rows]);
  }

  function exportAccountingCsv(format: "freee" | "moneyforward") {
    const headers =
      format === "freee"
        ? ["発生日", "勘定科目", "金額", "税区分", "取引先", "備考", "インボイス番号"]
        : [
            "取引日",
            "借方勘定科目",
            "借方金額",
            "借方税区分",
            "取引先",
            "摘要",
            "インボイス番号",
          ];
    const rows = exportDocuments.map(({ filename, record }) => {
      const description =
        record.details
          .map((detail) => detail.product_name.trim())
          .filter(Boolean)
          .join(" / ") || filename;
      const accountTitle =
        record.suggested_account_title?.trim() || "未設定";
      const transactionDate = record.document_date || record.invoice_date;
      const vendorName = record.issuer_name || record.company_name;
      const taxBreakdown = record.tax_rate_breakdown ?? "";

      return [
        transactionDate,
        accountTitle,
        record.total_amount,
        taxBreakdown,
        vendorName,
        description,
        record.invoice_number ?? "",
      ];
    });
    const filename =
      format === "freee" ? "freee_import.csv" : "moneyforward_import.csv";
    downloadCsv(filename, [headers, ...rows]);
  }

  async function exportExcel() {
    setIsExportingExcel(true);
    setRequestError("");
    try {
      const response = await fetch(`${API_BASE_URL}/api/invoices/export.xlsx`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(
          exportDocuments.map(({ filename, record }) => ({
            ...record,
            filename,
          })),
        ),
      });
      if (!response.ok) {
        const body = (await response.json()) as { detail?: unknown };
        throw new Error(
          typeof body.detail === "string"
            ? body.detail
            : "Excelファイルの出力に失敗しました。",
        );
      }

      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = "tax_documents.xlsx";
      link.click();
      URL.revokeObjectURL(url);
    } catch (error) {
      setRequestError(
        error instanceof Error
          ? error.message
          : "Excelファイルの出力に失敗しました。",
      );
    } finally {
      setIsExportingExcel(false);
    }
  }

  async function validateInvoice() {
    if (!record) return;

    setIsValidating(true);
    setRequestError("");
    try {
      const response = await fetch(`${API_BASE_URL}/api/invoices/validate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(record),
      });

      if (!response.ok) {
        const body = (await response.json()) as { detail?: unknown };
        const detail =
          typeof body.detail === "string"
            ? body.detail
            : JSON.stringify(body.detail ?? "再検算に失敗しました");
        throw new Error(detail);
      }

      const result = (await response.json()) as ValidateResponse;
      if (activeView === "history") {
        setHistoryRecords((current) =>
          current.map((document) =>
            document.id === selectedHistoryId
              ? { ...document, amount_check: result.amount_check }
              : document,
          ),
        );
        setHistoryValidationErrors(result.errors);
      } else {
        setDocuments((current) =>
          current.map((document) =>
            document.id === selectedDocumentId && document.record
              ? {
                  ...document,
                  record: {
                    ...document.record,
                    amount_check: result.amount_check,
                  },
                  validationErrors: result.errors,
                }
              : document,
          ),
        );
      }
    } catch (error) {
      setRequestError(
        error instanceof Error
          ? error.message
          : "再検算に失敗しました。バックエンドの接続を確認してください。",
      );
    } finally {
      setIsValidating(false);
    }
  }

  function updateSelectedRecord(
    updater: (current: InvoiceRecordSchema) => InvoiceRecordSchema,
  ) {
    if (activeView === "history") {
      const selectedRecord = historyRecords.find(
        (document) => document.id === selectedHistoryId,
      );
      if (!selectedRecord || selectedHistoryId === null) return;
      const updatedRecord = updater(selectedRecord);
      setHistoryRecords((current) =>
        current.map((document) =>
          document.id === selectedHistoryId ? updatedRecord : document,
        ),
      );
      return;
    }

    setDocuments((current) =>
      current.map((document) =>
        document.id === selectedDocumentId && document.record
          ? { ...document, record: updater(document.record) }
          : document,
      ),
    );
  }

  function updateRecord<K extends keyof InvoiceRecordSchema>(
    key: K,
    value: InvoiceRecordSchema[K],
  ) {
    updateSelectedRecord((current) => ({ ...current, [key]: value }));
  }

  function updateIssuerName(value: string) {
    updateSelectedRecord((current) => ({
      ...current,
      company_name: value,
      issuer_name: value,
    }));
  }

  function updateDocumentDate(value: string) {
    updateSelectedRecord((current) => ({
      ...current,
      invoice_date: value,
      document_date: value,
    }));
  }

  function updateDetail(
    index: number,
    key: "product_name" | "amount",
    value: string,
  ) {
    updateSelectedRecord((current) => ({
      ...current,
      details: current.details.map((detail, detailIndex) =>
        detailIndex === index
          ? {
              ...detail,
              [key]: key === "amount" ? Number(value) || 0 : value,
            }
          : detail,
      ),
    }));
  }

  async function saveRecord() {
    if (!record || record.id === null) return;

    setIsSavingRecord(true);
    setRequestError("");
    try {
      const response = await fetch(
        `${API_BASE_URL}/api/documents/${record.id}`,
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(record),
        },
      );
      if (!response.ok) {
        const body = (await response.json()) as { detail?: unknown };
        throw new Error(
          typeof body.detail === "string"
            ? body.detail
            : "変更を保存できませんでした。",
        );
      }

      const savedRecord = (await response.json()) as InvoiceRecordSchema;
      if (activeView === "history") {
        setHistoryRecords((current) =>
          current.map((document) =>
            document.id === savedRecord.id ? savedRecord : document,
          ),
        );
        await loadHistory();
      } else {
        setDocuments((current) =>
          current.map((document) =>
            document.id === selectedDocumentId
              ? { ...document, record: savedRecord }
              : document,
          ),
        );
      }
    } catch (error) {
      setRequestError(
        error instanceof Error ? error.message : "変更を保存できませんでした。",
      );
    } finally {
      setIsSavingRecord(false);
    }
  }

  async function deleteHistoryRecord(document: InvoiceRecordSchema) {
    if (
      document.id === null ||
      !window.confirm(`「${document.filename}」を履歴から削除しますか？`)
    ) {
      return;
    }

    setRequestError("");
    try {
      const response = await fetch(
        `${API_BASE_URL}/api/documents/${document.id}`,
        { method: "DELETE" },
      );
      if (!response.ok) {
        const body = (await response.json()) as { detail?: unknown };
        throw new Error(
          typeof body.detail === "string"
            ? body.detail
            : "書類を削除できませんでした。",
        );
      }

      await loadHistory();
    } catch (error) {
      setRequestError(
        error instanceof Error ? error.message : "書類を削除できませんでした。",
      );
    }
  }

  async function reanalyzeHistoryRecord(document: InvoiceRecordSchema) {
    if (document.id === null || reanalyzingId !== null) return;

    setReanalyzingId(document.id);
    setRequestError("");
    try {
      const response = await fetch(
        `${API_BASE_URL}/api/documents/${document.id}/reanalyze`,
        { method: "POST" },
      );
      if (!response.ok) {
        const body = (await response.json()) as { detail?: unknown };
        throw new Error(
          typeof body.detail === "string"
            ? body.detail
            : "再解析に失敗しました。",
        );
      }

      const updatedRecord = (await response.json()) as InvoiceRecordSchema;
      setHistoryRecords((current) =>
        current.map((item) =>
          item.id === updatedRecord.id ? updatedRecord : item,
        ),
      );
      await loadHistory();
    } catch (error) {
      setRequestError(
        error instanceof Error ? error.message : "再解析に失敗しました。",
      );
    } finally {
      setReanalyzingId(null);
    }
  }

  const isPdf =
    activeView === "history"
      ? selectedHistoryDocument?.filename.toLowerCase().endsWith(".pdf")
      : sourceFile?.type === "application/pdf" ||
        sourceFile?.name.toLowerCase().endsWith(".pdf");
  const activePreviewUrl =
    activeView === "history" ? historyPreviewUrl : previewUrl;
  const selectedFilename =
    activeView === "history"
      ? selectedHistoryDocument?.filename
      : sourceFile?.name;
  const isPurchaseDocument =
    record?.document_type === "receipt" ||
    record?.document_type === "ryoshusho";
  const issuerLabel =
    record?.document_type === "other"
      ? "発行元"
      : isPurchaseDocument
        ? "店舗名"
        : "会社名";
  const dateLabel =
    record?.document_type === "other"
      ? "書類日"
      : isPurchaseDocument
        ? "購入日"
        : "請求日";
  const hasAmountIssue = record?.amount_check === "NG";
  const completedCount = documents.filter(
    (document) => document.status === "complete",
  ).length;
  const isExportDisabled =
    (activeView === "history" ? exportDocuments.length : completedCount) === 0;
  const processedCount = documents.filter(
    (document) =>
      document.status === "complete" || document.status === "error",
  ).length;
  const completedAmount = documents.reduce(
    (sum, document) =>
      document.status === "complete"
        ? sum + (document.record?.total_amount ?? 0)
        : sum,
    0,
  );
  const issueMessages = [
    ...validationErrors,
    ...(record?.ai_result.issues ?? []),
  ].filter((message, index, messages) => messages.indexOf(message) === index);

  return (
    <div className="min-h-screen bg-[#f4f7f5] text-slate-800">
      <header className="sticky top-0 z-10 border-b border-slate-200/80 bg-white/95 backdrop-blur">
        <div className="mx-auto flex min-h-[76px] max-w-[1600px] flex-wrap items-center justify-between gap-3 px-5 py-3 sm:px-8">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-emerald-800 text-white shadow-sm">
              <span className="text-sm font-bold tracking-tight">IR</span>
            </div>
            <div>
              <p className="text-sm font-bold tracking-tight text-slate-900">
                Invoice Review
              </p>
              <p className="mt-0.5 text-[11px] font-medium tracking-wide text-slate-500">
                請求書チェック
              </p>
            </div>
          </div>

          <div className="flex items-center gap-3">
            <span className="hidden text-xs text-slate-500 sm:block">
              請求書画像/PDFをアップロードして解析
            </span>
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept=".png,.jpg,.jpeg,.pdf,image/png,image/jpeg,application/pdf"
              className="hidden"
              onChange={handleFileChange}
            />
            <input
              ref={cameraInputRef}
              type="file"
              accept="image/*"
              capture="environment"
              className="hidden"
              onChange={handleFileChange}
            />
            <button
              type="button"
              onClick={() => {
                setActiveView("workspace");
                fileInputRef.current?.click();
              }}
              className="inline-flex items-center gap-2 rounded-lg bg-emerald-800 px-4 py-2.5 text-sm font-semibold text-white shadow-sm transition hover:bg-emerald-900"
            >
              <span aria-hidden="true" className="text-lg leading-none">
                +
              </span>
              <span>ファイルを追加</span>
            </button>
            <button
              type="button"
              onClick={() => {
                setActiveView("workspace");
                cameraInputRef.current?.click();
              }}
              className="inline-flex items-center gap-2 rounded-lg border border-emerald-800 px-3 py-2.5 text-sm font-semibold text-emerald-900 transition hover:bg-emerald-50 sm:px-4"
            >
              <span aria-hidden="true">⌖</span>
              <span className="sm:hidden">撮影</span>
              <span className="hidden sm:inline">カメラで撮影</span>
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1600px] px-4 py-6 sm:px-8 sm:py-8">
        <div className="view-header mb-5 flex flex-wrap items-end justify-between gap-3">
          <div>
            <p className="text-xs font-semibold uppercase tracking-[0.16em] text-emerald-800">
              {activeView === "workspace"
                ? "Document workspace"
                : "Saved documents"}
            </p>
            <h1 className="mt-1.5 text-xl font-bold tracking-tight text-slate-900 sm:text-2xl">
              {activeView === "workspace" ? "書類の確認・修正" : "保存済み一覧"}
            </h1>
          </div>
          <div className="view-tabs flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setActiveView("workspace")}
              aria-pressed={activeView === "workspace"}
              className={`rounded-lg px-3 py-2 text-xs font-semibold transition ${
                activeView === "workspace"
                  ? "bg-emerald-800 text-white"
                  : "border border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
              }`}
            >
              解析ワークスペース
            </button>
            <button
              type="button"
              onClick={() => {
                setActiveView("history");
                void loadHistory();
              }}
              aria-pressed={activeView === "history"}
              className={`rounded-lg px-3 py-2 text-xs font-semibold transition ${
                activeView === "history"
                  ? "bg-emerald-800 text-white"
                  : "border border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
              }`}
            >
              保存済み一覧
            </button>
            {record && (
              <div className="flex flex-wrap items-center gap-2">
              <span className="flex items-center gap-2 rounded-full border border-slate-200 bg-white px-3 py-1.5 text-xs text-slate-600 shadow-sm">
                <span className="h-2 w-2 rounded-full bg-emerald-600" />
                {getDocumentTypeLabel(record.document_type)}
              </span>
              <span
                className={`rounded-full px-3 py-1.5 text-xs font-semibold ${
                  record.extraction_method !== "rule"
                    ? "bg-violet-100 text-violet-800"
                    : "bg-slate-100 text-slate-600"
                }`}
              >
                {record.extraction_method === "gemini_fallback"
                  ? "AI抽出（Gemini）"
                  : record.extraction_method === "ai_only"
                    ? "AI直行（Gemini）"
                    : "ルール抽出"}
              </span>
              </div>
            )}
          </div>
        </div>

        {activeView === "workspace" && (
          <section className="mb-5 overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-panel">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 px-5 py-4">
            <div>
              <h2 className="text-sm font-bold text-slate-900">
                解析キュー / 書類一覧
              </h2>
              <p className="mt-1 text-xs text-slate-500">
                ファイルは1件ずつ順番に解析します
              </p>
            </div>
            <div className="mobile-export-actions flex flex-wrap items-center gap-2 text-xs">
              <label className="flex items-center gap-2 text-slate-600">
                解析モード
                <select
                  value={analysisMode}
                  onChange={(event) =>
                    setAnalysisMode(
                      event.target.value === "ai_only" ? "ai_only" : "hybrid",
                    )
                  }
                  className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 focus:border-emerald-700 focus:outline-none"
                >
                  <option value="hybrid">ハイブリッド</option>
                  <option value="ai_only">AI直行（Geminiのみ）</option>
                </select>
              </label>
              <span className="rounded-full bg-slate-100 px-3 py-1.5 font-medium text-slate-700">
                処理済み {processedCount}/{documents.length}件
              </span>
              <span className="rounded-full bg-emerald-50 px-3 py-1.5 font-medium text-emerald-800">
                完了 {completedCount}件
              </span>
              <span className="rounded-full bg-emerald-50 px-3 py-1.5 font-semibold text-emerald-900">
                合計 ¥{formatAmount(completedAmount)}
              </span>
              {isQueueRunning && (
                <span className="text-emerald-700">キュー処理中</span>
              )}
              <button
                type="button"
                onClick={exportCsv}
                disabled={isExportDisabled}
                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 font-semibold text-slate-700 transition hover:border-emerald-700 hover:text-emerald-800 disabled:cursor-not-allowed disabled:bg-slate-100 disabled:text-slate-400"
              >
                CSV出力
              </button>
              <button
                type="button"
                onClick={() => void exportExcel()}
                disabled={isExportDisabled || isExportingExcel}
                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 font-semibold text-slate-700 transition hover:border-emerald-700 hover:text-emerald-800 disabled:cursor-not-allowed disabled:bg-slate-100 disabled:text-slate-400"
              >
                {isExportingExcel ? "Excel作成中..." : "Excel出力"}
              </button>
            </div>
          </div>
          {documents.length === 0 ? (
            <p className="px-5 py-6 text-center text-xs text-slate-500">
              ファイルを追加するか、プレビュー領域へ複数の書類をドロップしてください。
            </p>
          ) : (
            <div className="max-h-80 divide-y divide-slate-100 overflow-y-auto">
              {documents.map((document, index) => (
                <div
                  key={document.id}
                  className={`flex items-center gap-3 px-3 py-2 sm:px-4 ${
                    selectedDocumentId === document.id
                      ? "bg-emerald-50/70"
                      : "hover:bg-slate-50"
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => setSelectedDocumentId(document.id)}
                    aria-pressed={selectedDocumentId === document.id}
                    className="flex min-w-0 flex-1 items-center gap-3 py-1 text-left"
                  >
                    <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-slate-100 text-xs font-semibold text-slate-600">
                      {index + 1}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-medium text-slate-800">
                        {document.file.name}
                      </span>
                      <span className="mt-0.5 flex flex-wrap gap-x-2 text-[11px] text-slate-500">
                        {document.record && (
                          <>
                            <span>
                              {getDocumentTypeLabel(
                                document.record.document_type,
                              )}
                            </span>
                            <span>
                              ¥{formatAmount(document.record.total_amount)}
                            </span>
                          </>
                        )}
                        {document.error && (
                          <span className="text-red-700">
                            {document.error}
                          </span>
                        )}
                      </span>
                    </span>
                    <span
                      className={`shrink-0 rounded-full px-2.5 py-1 text-[11px] font-semibold ${
                        document.status === "complete"
                          ? "bg-emerald-100 text-emerald-800"
                          : document.status === "processing"
                            ? "bg-sky-100 text-sky-800"
                            : document.status === "error"
                              ? "bg-red-100 text-red-800"
                              : "bg-slate-100 text-slate-600"
                      }`}
                    >
                      {getQueueStatusLabel(document.status)}
                    </span>
                  </button>
                  {document.status === "error" && (
                    <button
                      type="button"
                      onClick={() => retryDocument(document)}
                      className="shrink-0 rounded-md border border-red-200 px-2.5 py-1.5 text-xs font-semibold text-red-700 transition hover:bg-red-50"
                    >
                      再試行
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}
          </section>
        )}

        {activeView === "history" && (
          <section className="mb-5 overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-panel">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 px-5 py-4">
              <div>
                <h2 className="text-sm font-bold text-slate-900">保存済み書類</h2>
                <p className="mt-1 text-xs text-slate-500">
                  解析結果は自動保存されます。期間や確認状態で絞り込めます。
                </p>
              </div>
              <div className="mobile-export-actions flex flex-wrap items-center gap-2 text-xs">
                <span className="rounded-full bg-emerald-50 px-3 py-1.5 font-medium text-emerald-800">
                  {filteredHistoryRecords.length}件
                </span>
                <span className="rounded-full bg-emerald-50 px-3 py-1.5 font-semibold text-emerald-900">
                  合計 ¥{formatAmount(historyTotalAmount)}
                </span>
                <button
                  type="button"
                  onClick={exportCsv}
                  disabled={isExportDisabled}
                  className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 font-semibold text-slate-700 transition hover:border-emerald-700 hover:text-emerald-800 disabled:cursor-not-allowed disabled:bg-slate-100 disabled:text-slate-400"
                >
                  CSV出力
                </button>
                <button
                  type="button"
                  onClick={() => void exportExcel()}
                  disabled={isExportDisabled || isExportingExcel}
                  className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 font-semibold text-slate-700 transition hover:border-emerald-700 hover:text-emerald-800 disabled:cursor-not-allowed disabled:bg-slate-100 disabled:text-slate-400"
                >
                  {isExportingExcel ? "Excel作成中..." : "Excel出力"}
                </button>
                <button
                  type="button"
                  onClick={() => exportAccountingCsv("freee")}
                  disabled={isExportDisabled}
                  className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 font-semibold text-slate-700 transition hover:border-emerald-700 hover:text-emerald-800 disabled:cursor-not-allowed disabled:bg-slate-100 disabled:text-slate-400"
                >
                  freee用CSV
                </button>
                <button
                  type="button"
                  onClick={() => exportAccountingCsv("moneyforward")}
                  disabled={isExportDisabled}
                  className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 font-semibold text-slate-700 transition hover:border-emerald-700 hover:text-emerald-800 disabled:cursor-not-allowed disabled:bg-slate-100 disabled:text-slate-400"
                >
                  マネーフォワード用CSV
                </button>
              </div>
            </div>

            <form
              className="history-filters flex flex-wrap items-end gap-3 border-b border-slate-100 bg-slate-50/70 px-5 py-4"
              onSubmit={(event) => {
                event.preventDefault();
                void loadHistory(historyStartDate, historyEndDate);
              }}
            >
              <label className="history-filter-field text-xs font-semibold text-slate-600">
                開始日
                <input
                  type="date"
                  value={historyStartDate}
                  onChange={(event) => setHistoryStartDate(event.target.value)}
                  className="mt-1 block rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-normal text-slate-800"
                />
              </label>
              <label className="history-filter-field text-xs font-semibold text-slate-600">
                終了日
                <input
                  type="date"
                  value={historyEndDate}
                  onChange={(event) => setHistoryEndDate(event.target.value)}
                  className="mt-1 block rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-normal text-slate-800"
                />
              </label>
              <label className="history-filter-field history-invoice-filter text-xs font-semibold text-slate-600">
                インボイス登録番号
                <select
                  value={invoiceNumberFilter}
                  onChange={(event) => {
                    const value = event.target.value;
                    if (
                      value === "all" ||
                      value === "with_number" ||
                      value === "without_number"
                    ) {
                      changeInvoiceNumberFilter(value);
                    }
                  }}
                  className="mt-1 block rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-normal text-slate-800"
                >
                  <option value="all">すべて</option>
                  <option value="with_number">登録番号あり</option>
                  <option value="without_number">登録番号なし</option>
                </select>
              </label>
              <label className="history-review-filter flex items-center gap-2 pb-2 text-xs font-semibold text-slate-600">
                <input
                  type="checkbox"
                  checked={showNeedsReviewOnly}
                  onChange={(event) =>
                    changeNeedsReviewFilter(event.target.checked)
                  }
                  className="h-4 w-4 rounded border-slate-300 text-amber-700 focus:ring-amber-600"
                />
                要確認のみ表示
              </label>
              <button
                type="submit"
                disabled={isLoadingHistory}
                className="rounded-lg bg-emerald-800 px-3 py-2 text-xs font-semibold text-white transition hover:bg-emerald-900 disabled:cursor-wait disabled:opacity-60"
              >
                {isLoadingHistory ? "読み込み中..." : "絞り込む"}
              </button>
              <button
                type="button"
                onClick={showCurrentMonth}
                className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
              >
                今月
              </button>
              <button
                type="button"
                onClick={showCurrentFiscalYear}
                className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
              >
                今年度
              </button>
            </form>

            <div className="border-b border-slate-100 px-5 py-4">
              <h3 className="mb-3 text-xs font-bold text-slate-700">
                勘定科目別サマリー
              </h3>
              {accountSummary.length === 0 ? (
                <p className="text-xs text-slate-500">
                  集計対象の書類はありません。
                </p>
              ) : (
                <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                  {accountSummary.map(([accountTitle, summary]) => (
                    <div
                      key={accountTitle}
                      className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2.5"
                    >
                      <p className="truncate text-xs font-semibold text-slate-600">
                        {accountTitle}
                      </p>
                      <p className="mt-1 flex items-center gap-3 text-sm font-bold tabular-nums text-slate-900">
                        ¥{formatAmount(summary.totalAmount)}
                        <span className="text-[11px] font-medium text-slate-500">
                          {summary.count}件
                        </span>
                      </p>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {filteredHistoryRecords.length === 0 ? (
              <p className="px-5 py-8 text-center text-xs text-slate-500">
                {isLoadingHistory
                  ? "履歴を読み込んでいます..."
                  : historyRecords.length === 0
                    ? "保存済み書類はありません。"
                    : "条件に一致する保存済み書類はありません。"}
              </p>
            ) : (
              <div className="max-h-80 divide-y divide-slate-100 overflow-y-auto">
                {filteredHistoryRecords.map((document, index) => (
                  <div
                    key={document.id ?? `${document.filename}-${index}`}
                    className={`history-document-row flex flex-col items-stretch gap-2 px-3 py-3 sm:flex-row sm:items-center sm:gap-3 sm:py-2 sm:px-4 ${
                      selectedHistoryId === document.id
                        ? "bg-emerald-50/70"
                        : "hover:bg-slate-50"
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedHistoryId(document.id);
                        setHistoryValidationErrors([]);
                      }}
                      aria-pressed={selectedHistoryId === document.id}
                      className="history-document-select flex min-w-0 flex-1 items-center gap-3 py-1 text-left"
                    >
                      <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-slate-100 text-xs font-semibold text-slate-600">
                        {index + 1}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-sm font-medium text-slate-800">
                          {document.filename}
                        </span>
                        <span className="mt-0.5 flex flex-wrap gap-x-2 text-[11px] text-slate-500">
                          <span>{getDocumentTypeLabel(document.document_type)}</span>
                          <span>
                            {document.document_date || document.invoice_date || "日付なし"}
                          </span>
                          <span>{document.issuer_name || document.company_name}</span>
                          <span>¥{formatAmount(document.total_amount)}</span>
                          {document.needs_review && (
                            <span className="rounded-full bg-amber-100 px-2 py-0.5 font-semibold text-amber-800">
                              要確認
                            </span>
                          )}
                          {document.possible_duplicate && (
                            <span className="rounded-full bg-red-100 px-2 py-0.5 font-semibold text-red-800">
                              重複候補
                            </span>
                          )}
                        </span>
                      </span>
                    </button>
                    <div className="history-document-actions flex shrink-0 justify-end gap-2">
                      <button
                        type="button"
                        onClick={() => void reanalyzeHistoryRecord(document)}
                        disabled={reanalyzingId !== null}
                        className="shrink-0 rounded-md border border-emerald-200 px-3 py-2 text-xs font-semibold text-emerald-800 transition hover:bg-emerald-50 disabled:cursor-wait disabled:opacity-50"
                      >
                        {reanalyzingId === document.id ? "再解析中..." : "再解析"}
                      </button>
                      <button
                        type="button"
                        onClick={() => void deleteHistoryRecord(document)}
                        className="shrink-0 rounded-md border border-red-200 px-3 py-2 text-xs font-semibold text-red-700 transition hover:bg-red-50"
                      >
                        削除
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>
        )}

        {requestError && (
          <div
            role="alert"
            className="mb-5 flex items-start gap-3 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
          >
            <span className="mt-0.5 font-bold" aria-hidden="true">
              !
            </span>
            <p>{requestError}</p>
          </div>
        )}

        <div className="grid gap-5 lg:min-h-[calc(100vh-190px)] lg:grid-cols-[minmax(0,1.04fr)_minmax(420px,0.96fr)]">
          <section className="flex min-h-[480px] flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-panel">
            <div className="flex items-center justify-between border-b border-slate-100 px-5 py-4">
              <div>
                <h2 className="text-sm font-bold text-slate-900">原本プレビュー</h2>
                <p className="mt-1 text-xs text-slate-500">
                  {activeView === "history"
                    ? "保存済みの原本"
                    : "アップロードした書類"}
                </p>
              </div>
              {selectedFilename && (
                <span className="max-w-[45%] truncate rounded-md bg-slate-100 px-2.5 py-1.5 text-xs text-slate-600">
                  {selectedFilename}
                </span>
              )}
            </div>

            <div
              onDragOver={
                activeView === "workspace"
                  ? (event) => {
                      event.preventDefault();
                      setIsDragging(true);
                    }
                  : undefined
              }
              onDragLeave={
                activeView === "workspace"
                  ? () => setIsDragging(false)
                  : undefined
              }
              onDrop={activeView === "workspace" ? handleDrop : undefined}
              className={`relative flex flex-1 items-center justify-center overflow-hidden p-4 transition-colors sm:p-7 ${
                isDragging ? "bg-emerald-50" : "bg-[#eef2f0]"
              }`}
            >
              {isDragging && (
                <div className="pointer-events-none absolute inset-3 z-[1] rounded-xl border-2 border-dashed border-emerald-600" />
              )}
              {activePreviewUrl && isPdf ? (
                <iframe
                  src={`${activePreviewUrl}#toolbar=0`}
                  title="請求書 PDF プレビュー"
                  className="h-full min-h-[430px] w-full rounded-lg border border-slate-200 bg-white"
                />
              ) : activePreviewUrl ? (
                <img
                  src={activePreviewUrl}
                  alt="アップロードした請求書"
                  className="max-h-[min(72vh,900px)] max-w-full rounded-lg object-contain shadow-md"
                />
              ) : activeView === "history" ? (
                <p className="px-6 text-center text-xs text-slate-500">
                  {selectedHistoryDocument
                    ? "原本を読み込んでいます..."
                    : "一覧から書類を選択すると原本を表示します。"}
                </p>
              ) : (
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  className="flex min-h-[340px] w-full max-w-lg flex-col items-center justify-center rounded-xl border-2 border-dashed border-slate-300 bg-white/70 px-6 text-center transition hover:border-emerald-500 hover:bg-white"
                >
                  <span className="mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-emerald-50 text-2xl text-emerald-800">
                    ↑
                  </span>
                  <span className="text-sm font-semibold text-slate-800">
                    請求書をアップロード
                  </span>
                  <span className="mt-2 text-xs leading-5 text-slate-500">
                    PNG、JPG、JPEG または PDF
                    <br />
                    ファイルを選択して解析を開始します
                  </span>
                </button>
              )}
              {isSelectedAnalyzing && (
                <div className="absolute inset-0 flex items-center justify-center bg-white/70 backdrop-blur-[2px]">
                  <div className="rounded-xl border border-slate-200 bg-white px-5 py-4 text-center shadow-lg">
                    <div className="mx-auto mb-2 h-6 w-6 animate-spin rounded-full border-2 border-emerald-800 border-t-transparent" />
                    <p className="text-sm font-semibold text-slate-800">
                      請求書を解析しています
                    </p>
                    <p className="mt-1 text-xs text-slate-500">
                      完了までそのままお待ちください
                    </p>
                  </div>
                </div>
              )}
            </div>
            <div className="flex items-center justify-between border-t border-slate-100 px-5 py-3 text-[11px] text-slate-500">
              <span>プレビューはこのブラウザー内に表示されます</span>
              <span>原本と抽出内容を照合してください</span>
            </div>
          </section>

          <section className="flex min-h-[480px] flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-panel">
            <div className="flex items-center justify-between border-b border-slate-100 px-5 py-4">
              <div>
                <h2 className="text-sm font-bold text-slate-900">
                  {activeView === "history" ? "保存済み内容" : "抽出内容"}
                </h2>
                <p className="mt-1 text-xs text-slate-500">
                  {activeView === "history"
                    ? "内容を編集して保存できます"
                    : "読み取り結果を確認・修正できます"}
                </p>
              </div>
              <div
                className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-bold ${
                  !record
                    ? "bg-slate-100 text-slate-500"
                    : hasAmountIssue
                      ? "bg-amber-100 text-amber-800"
                      : "bg-emerald-100 text-emerald-800"
                }`}
              >
                <span aria-hidden="true">
                  {!record ? "—" : hasAmountIssue ? "!" : "✓"}
                </span>
                {!record
                  ? "未解析"
                  : hasAmountIssue
                    ? "要確認"
                    : "金額一致"}
              </div>
            </div>

            <div className="flex-1 space-y-6 overflow-y-auto p-5 sm:p-6">
              {record ? (
                <>
                  {record.needs_review && (
                    <div
                      role="alert"
                      className="rounded-xl border border-amber-200 bg-amber-50 p-4 text-xs leading-5 text-amber-900"
                    >
                      Gemini解析に失敗し、ルール抽出結果を保存しています。内容を確認してください。
                    </div>
                  )}
                  {record.possible_duplicate && (
                    <div
                      role="alert"
                      className="rounded-xl border border-red-200 bg-red-50 p-4 text-xs leading-5 text-red-900"
                    >
                      同じ書類が登録されている可能性があります。
                    </div>
                  )}
                  {hasAmountIssue && (
                    <div className="rounded-xl border border-amber-200 bg-amber-50 p-4">
                      <div className="flex items-start gap-3">
                        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-amber-100 text-sm font-bold text-amber-800">
                          !
                        </span>
                        <div>
                          <p className="text-sm font-bold text-amber-900">
                            金額を確認してください
                          </p>
                          <p className="mt-1 text-xs leading-5 text-amber-800">
                            {issueMessages.length > 0
                              ? issueMessages.join(" / ")
                              : "明細合計と請求書の合計金額が一致していません。"}
                          </p>
                        </div>
                      </div>
                    </div>
                  )}
                  {!hasAmountIssue && issueMessages.length > 0 && (
                    <div className="rounded-xl border border-sky-200 bg-sky-50 p-4 text-sm text-sky-900">
                      <p className="font-semibold">AI 確認メモ</p>
                      <ul className="mt-2 list-inside list-disc space-y-1 text-xs leading-5">
                        {issueMessages.map((message, index) => (
                          <li key={`${index}-${message}`}>{message}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  <div className="grid gap-4 sm:grid-cols-2">
                    <label className="block">
                      <span className="mb-1.5 block text-xs font-semibold text-slate-600">
                        {issuerLabel}
                      </span>
                      <input
                        type="text"
                        value={record.issuer_name ?? record.company_name}
                        onChange={(event) => updateIssuerName(event.target.value)}
                        className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-900 transition placeholder:text-slate-400 hover:border-slate-300 focus:border-emerald-700 focus:outline-none"
                      />
                    </label>
                    <label className="block">
                      <span className="mb-1.5 block text-xs font-semibold text-slate-600">
                        {dateLabel}
                      </span>
                      <input
                        type="date"
                        value={record.document_date || record.invoice_date}
                        onChange={(event) => updateDocumentDate(event.target.value)}
                        className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-900 transition placeholder:text-slate-400 hover:border-slate-300 focus:border-emerald-700 focus:outline-none"
                      />
                    </label>
                  </div>

                  <div className="grid gap-4 sm:grid-cols-2">
                    <label className="block">
                      <span className="mb-1.5 block text-xs font-semibold text-slate-600">
                        インボイス登録番号（任意）
                      </span>
                      <input
                        type="text"
                        value={record.invoice_number ?? ""}
                        onChange={(event) =>
                          updateRecord(
                            "invoice_number",
                            event.target.value.trim() || null,
                          )
                        }
                        placeholder="T1234567890123"
                        className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-900 transition placeholder:text-slate-400 hover:border-slate-300 focus:border-emerald-700 focus:outline-none"
                      />
                    </label>
                    <label className="block">
                      <span className="mb-1.5 block text-xs font-semibold text-slate-600">
                        勘定科目候補
                      </span>
                      <select
                        value={record.suggested_account_title ?? ""}
                        onChange={(event) =>
                          updateRecord(
                            "suggested_account_title",
                            event.target.value || null,
                          )
                        }
                        className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-900 transition hover:border-slate-300 focus:border-emerald-700 focus:outline-none"
                      >
                        <option value="">未選択</option>
                        {record.suggested_account_title &&
                          !ACCOUNT_TITLES.includes(
                            record.suggested_account_title,
                          ) && (
                            <option value={record.suggested_account_title}>
                              {record.suggested_account_title}
                            </option>
                          )}
                        {ACCOUNT_TITLES.map((title) => (
                          <option key={title} value={title}>
                            {title}
                          </option>
                        ))}
                      </select>
                      <input
                        type="text"
                        value={record.suggested_account_title ?? ""}
                        onChange={(event) =>
                          updateRecord(
                            "suggested_account_title",
                            event.target.value || null,
                          )
                        }
                        placeholder="または勘定科目を直接入力"
                        aria-label="勘定科目を直接入力"
                        className="mt-2 w-full rounded-lg border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-900 transition placeholder:text-slate-400 hover:border-slate-300 focus:border-emerald-700 focus:outline-none"
                      />
                      {record.account_reason && (
                        <span className="mt-1.5 block text-[11px] leading-5 text-slate-500">
                          AI推定: {record.account_reason}
                        </span>
                      )}
                    </label>
                  </div>

                  <label className="block">
                    <span className="mb-1.5 block text-xs font-semibold text-slate-600">
                      税率ごとの内訳
                    </span>
                    <textarea
                      value={record.tax_rate_breakdown ?? ""}
                      onChange={(event) =>
                        updateRecord("tax_rate_breakdown", event.target.value)
                      }
                      rows={2}
                      placeholder="例: 10%対象 1,000円 / 軽減8%対象 500円"
                      className="w-full resize-y rounded-lg border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-900 transition placeholder:text-slate-400 hover:border-slate-300 focus:border-emerald-700 focus:outline-none"
                    />
                  </label>

                  <div>
                    <label className="block">
                      <span className="mb-1.5 block text-xs font-semibold text-slate-600">
                        合計金額
                      </span>
                      <div className="relative">
                        <input
                          type="number"
                          min="0"
                          value={record.total_amount}
                          onChange={(event) =>
                            updateRecord(
                              "total_amount",
                              Number(event.target.value) || 0,
                            )
                          }
                          className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2.5 pr-12 text-right text-base font-bold tabular-nums text-slate-900 transition hover:border-slate-300 focus:border-emerald-700 focus:outline-none"
                        />
                        <span className="pointer-events-none absolute right-3 top-1/2 -translate-y-1/2 text-sm text-slate-500">
                          円
                        </span>
                      </div>
                    </label>
                  </div>

                  <div>
                    <div className="mb-2 flex items-center justify-between">
                      <h3 className="text-xs font-bold text-slate-700">
                        明細
                      </h3>
                      <span className="text-xs text-slate-500">
                        {record.details.length} 件
                      </span>
                    </div>
                    {record.details.length > 0 ? (
                      <div className="overflow-hidden rounded-xl border border-slate-200">
                        <div className="grid grid-cols-[minmax(0,1fr)_132px] gap-3 bg-slate-50 px-3 py-2.5 text-[11px] font-semibold text-slate-500 sm:grid-cols-[minmax(0,1fr)_160px]">
                          <span>商品名</span>
                          <span className="text-right">金額</span>
                        </div>
                        {record.details.map((detail, index) => (
                          <div
                            key={`${index}-${detail.product_name}`}
                            className="grid grid-cols-[minmax(0,1fr)_132px] items-center gap-3 border-t border-slate-100 px-3 py-2.5 sm:grid-cols-[minmax(0,1fr)_160px]"
                          >
                            <input
                              type="text"
                              aria-label={`明細 ${index + 1} 商品名`}
                              value={detail.product_name}
                              onChange={(event) =>
                                updateDetail(
                                  index,
                                  "product_name",
                                  event.target.value,
                                )
                              }
                              className="min-w-0 rounded-md border border-transparent bg-transparent px-2 py-1.5 text-sm text-slate-800 transition hover:border-slate-200 focus:border-emerald-700 focus:bg-white focus:outline-none"
                            />
                            <div className="relative">
                              <input
                                type="number"
                                min="0"
                                aria-label={`明細 ${index + 1} 金額`}
                                value={detail.amount}
                                onChange={(event) =>
                                  updateDetail(
                                    index,
                                    "amount",
                                    event.target.value,
                                  )
                                }
                                className="w-full rounded-md border border-transparent bg-transparent px-2 py-1.5 pr-8 text-right text-sm tabular-nums text-slate-800 transition hover:border-slate-200 focus:border-emerald-700 focus:bg-white focus:outline-none"
                              />
                              <span className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 text-xs text-slate-400">
                                円
                              </span>
                            </div>
                          </div>
                        ))}
                        <div className="flex items-center justify-between border-t border-slate-200 bg-slate-50 px-4 py-3">
                          <span className="text-xs font-semibold text-slate-600">
                            明細合計
                          </span>
                          <span className="text-sm font-bold tabular-nums text-slate-900">
                            {formatAmount(
                              record.details.reduce(
                                (sum, detail) => sum + detail.amount,
                                0,
                              ),
                            )}
                            <span className="ml-1 text-xs font-normal text-slate-500">
                              円
                            </span>
                          </span>
                        </div>
                      </div>
                    ) : (
                      <p className="rounded-xl border border-dashed border-slate-300 px-4 py-6 text-center text-xs text-slate-500">
                        明細はありません
                      </p>
                    )}
                  </div>
                </>
              ) : (
                <div className="flex min-h-[310px] flex-col items-center justify-center rounded-xl border border-dashed border-slate-200 bg-slate-50/70 px-6 text-center">
                  <span className="mb-3 text-2xl text-slate-300" aria-hidden="true">
                    ◇
                  </span>
                  <p className="text-sm font-semibold text-slate-700">
                    {activeView === "history"
                      ? "一覧から保存済み書類を選択してください"
                      : isSelectedAnalyzing
                        ? "解析結果を準備しています"
                        : selectedDocument?.status === "error"
                          ? "この書類の解析に失敗しました"
                          : selectedDocument
                            ? "解析待ちです"
                            : "まだ解析結果がありません"}
                  </p>
                  <p className="mt-1.5 max-w-xs text-xs leading-5 text-slate-500">
                    {activeView === "workspace" &&
                    selectedDocument?.error
                      ? selectedDocument.error
                      : "一覧から書類を選択すると、抽出された情報をここで確認・修正できます。"}
                  </p>
                </div>
              )}
            </div>

            <div className="border-t border-slate-100 bg-white px-5 py-4 sm:px-6">
              <div className="mb-3 flex items-center justify-between text-xs">
                <span className="text-slate-500">AI 推奨</span>
                <span className="font-medium text-slate-700">
                  {record?.ai_result.recommendation || "解析後に表示されます"}
                </span>
              </div>
              {record?.id !== null && record?.id !== undefined && (
                <button
                  type="button"
                  onClick={() => void saveRecord()}
                  disabled={isSavingRecord}
                  className="mb-2 flex w-full items-center justify-center gap-2 rounded-lg border border-emerald-800 px-4 py-2.5 text-sm font-semibold text-emerald-900 transition hover:bg-emerald-50 disabled:cursor-not-allowed disabled:border-slate-300 disabled:text-slate-400"
                >
                  {isSavingRecord ? "保存中..." : "変更を保存"}
                </button>
              )}
              <button
                type="button"
                onClick={validateInvoice}
                disabled={!record || isValidating || isSelectedAnalyzing}
                className="flex w-full items-center justify-center gap-2 rounded-lg bg-emerald-800 px-4 py-3 text-sm font-semibold text-white shadow-sm transition hover:bg-emerald-900 disabled:cursor-not-allowed disabled:bg-slate-300"
              >
                {isValidating ? (
                  <>
                    <span className="h-4 w-4 animate-spin rounded-full border-2 border-white border-t-transparent" />
                    再検算中...
                  </>
                ) : (
                  <>
                    <span aria-hidden="true">↻</span>
                    再検算する
                  </>
                )}
              </button>
              <p className="mt-2 text-center text-[11px] text-slate-400">
                編集後の明細と合計金額を API で照合します
              </p>
            </div>
          </section>
        </div>
      </main>
    </div>
  );
}

export default App;
