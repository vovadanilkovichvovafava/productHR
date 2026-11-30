// ================================================================
// ResumeTab — единый компонент просмотра резюме кандидата.
//
// Вынесен ВЕРБАТИМ из AllCandidatesPage, чтобы «Все кандидаты» и воронка
// (RecruiterFunnelsPage) использовали ОДИН И ТОТ ЖЕ просмотрщик резюме —
// один источник истины, идентичное поведение. Экспортирует также
// useResumeSources (хук для подсчёта вкладок «Резюме» родителем).
// ================================================================
import { useState, useEffect, memo, createContext, useContext } from "react";
import { FileText, Eye, Download } from "lucide-react";
import toast from "react-hot-toast";
import {
  getEntityFiles,
  downloadEntityFile,
  type EntityFile,
} from "@/services/api/entities";
import type { KanbanCard } from "@/services/api/candidates";
import {
  buildResumeSources,
  isAiResumeFile,
  originalResumeFile,
  type ResumeSource,
} from "./model";
// Единый рендер ответа анкеты: ClickUp-вложение (JSON) → кликабельная ссылка,
// гео-JSON → адрес. Иначе объединённая анкета вываливает сырой JSON.
import { renderAnswer, isBlankAnswer } from "./ImportedParticipations";
import { parseServerDate } from "@/utils/date";

// ---------- откуда берутся файлы ----------
// Обычно — из живой карточки. Удалённую карточку корзина рисует тем же
// компонентом (владелец, 06.11.2026: «1 в 1 как обычная»), а файлы у неё
// лежат в слепке: она подменяет источник через EntityFilesContext.
export interface EntityFilesSource {
  list: (entityId: number) => Promise<EntityFile[]>;
  download: (entityId: number, fileId: number) => Promise<Blob>;
  /** Адрес для просмотра в браузере (PDF во вьюере). */
  url: (entityId: number, fileId: number) => string;
}

export const liveEntityFiles: EntityFilesSource = {
  list: getEntityFiles,
  download: downloadEntityFile,
  url: (entityId, fileId) => `/api/entities/${entityId}/files/${fileId}/download`,
};

export const EntityFilesContext = createContext<EntityFilesSource>(liveEntityFiles);

// ---------- helpers (приватные копии — изоляция модуля) ----------

function formatDateFull(dateStr: string): string {
  return parseServerDate(dateStr).toLocaleString("ru", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function HfSkeletonBlock({ className }: { className: string }) {
  return <div className={`hf-loading-skeleton ${className}`} />;
}

// ---------- Imported (ClickUp) questionnaire ----------

const IMPORT_QUESTIONNAIRE_EXTRA_LABELS: Record<string, string> = {
  location: "Местонахождение",
};

function normalizeImportedValue(v: unknown): string {
  if (v == null) return "";
  if (typeof v === "string") return v.trim();
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  if (Array.isArray(v))
    return v.map((x) => normalizeImportedValue(x)).filter(Boolean).join(", ");
  return "";
}

type QaPair = { question: string; answer: string };

function parseFormSubmission(description: string): QaPair[] {
  if (!description) return [];
  const pairs: QaPair[] = [];
  let question: string | null = null;
  let answer: string[] = [];
  const flush = () => {
    if (question != null) {
      pairs.push({
        question: question.replace(/:+\s*$/, "").trim(),
        answer: answer.join("\n").trim(),
      });
    }
  };
  for (const rawLine of description.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    if (line.endsWith(":")) {
      flush();
      question = line;
      answer = [];
    } else if (question != null) {
      answer.push(rawLine);
    }
  }
  flush();
  return pairs.filter((p) => p.question);
}

type MergedFrom = {
  entity_id: number;
  name: string | null;
  merged_at: string;
  merged_by: number;
  merged_by_name: string | null;
  extra_data: Record<string, unknown>;
};

function getImportedQuestionnaire(card: KanbanCard): {
  rows: Array<{ label: string; value: string }>;
  clickupUrl: string | null;
} {
  const ed = card.extra_data as Record<string, unknown> | undefined;
  let rows: Array<{ label: string; value: string }> = [];
  let clickupUrl: string | null = null;
  if (ed) {
    clickupUrl = typeof ed.clickup_url === "string" ? ed.clickup_url : null;

    // 1) Структурированные пары, если бэк их когда-нибудь положит сам.
    const formQa = ed.form_qa;
    if (Array.isArray(formQa) && formQa.length > 0) {
      rows = formQa
        .map((p) => {
          const o = (p ?? {}) as Record<string, unknown>;
          return {
            label: normalizeImportedValue(o.question ?? o.q),
            value: normalizeImportedValue(o.answer ?? o.a),
          };
        })
        .filter((r) => r.label && r.value && !isBlankAnswer(r.value));
    }

    // 2) Иначе парсим текст формы из description — достоверные пары Q→A.
    if (rows.length === 0) {
      rows = parseFormSubmission(normalizeImportedValue(ed.description))
        .map((p) => ({ label: p.question, value: p.answer }))
        .filter((r) => r.label && r.value && !isBlankAnswer(r.value));
    }

    // 3) Фолбэк (списки без формы): сырые cf:* поля как есть.
    if (rows.length === 0) {
      for (const [k, raw] of Object.entries(ed)) {
        let label: string | null = null;
        if (k.startsWith("cf:")) label = k.slice(3).trim();
        else if (k in IMPORT_QUESTIONNAIRE_EXTRA_LABELS)
          label = IMPORT_QUESTIONNAIRE_EXTRA_LABELS[k];
        else continue;
        const value = normalizeImportedValue(raw);
        if (!value || value === "-" || value === "–") continue;
        rows.push({ label: label || k, value });
      }
    }
  }
  return { rows, clickupUrl };
}

// HR-рекрутёр кандидата. В ClickUp это assignee ("Инна HR") и/или папка
// воронки ("Sandbox - Инна"). Имена рекрутёров уникальны (подтверждено
// админом), поэтому матчим по имени и показываем полное ФИО.
const RECRUITER_FULL_NAMES: Record<string, string> = {
  анастасия: "Пивень Анастасия",
  инна: "Инна Кравчук",
  регина: "Регина Рахманкулова",
  мария: "Голикова Мария",
  яна: "Дудкина Яна",
  эльвира: "Ефименко Эльвира",
};

function resolveRecruiter(
  extra: Record<string, unknown> | undefined,
): string | null {
  if (!extra) return null;
  const explicit = normalizeImportedValue(extra.recruiter);
  if (explicit) return explicit;
  const haystacks = [extra.assignees, extra.funnel_folder, extra.funnel_list]
    .map((x) => (typeof x === "string" ? x.toLowerCase() : ""))
    .join(" | ");
  for (const [firstName, fullName] of Object.entries(RECRUITER_FULL_NAMES)) {
    if (haystacks.includes(firstName)) return fullName;
  }
  return null;
}

// Внешняя ссылка на резюме (hh/rabota.by) для архивных импортов: своего AI-резюме
// нет, но у большинства кандидатов ссылка лежит в ответах анкеты прохождений.
const RESUME_URL_RE = /(https?:\/\/(?:www\.)?(?:hh\.ru|rabota\.by)\/resume\/[0-9a-zA-Z]+)/i;

function findExternalResume(card: KanbanCard): string | null {
  const src = card.source_url || "";
  const sm = RESUME_URL_RE.exec(src);
  if (sm) return sm[1];
  const ed = card.extra_data as Record<string, unknown> | undefined;
  const parts = Array.isArray(ed?.participations)
    ? (ed!.participations as Array<Record<string, unknown>>)
    : [];
  for (const p of parts) {
    const anketa = Array.isArray(p.anketa)
      ? (p.anketa as Array<Record<string, unknown>>)
      : [];
    for (const qa of anketa) {
      const m = RESUME_URL_RE.exec(String(qa.answer ?? ""));
      if (m) return m[1];
    }
  }
  return null;
}

const ImportedQuestionnaire = memo(function ImportedQuestionnaire({
  card,
}: {
  card: KanbanCard;
}) {
  const { rows } = getImportedQuestionnaire(card);
  const recruiter = resolveRecruiter(
    card.extra_data as Record<string, unknown> | undefined,
  );
  if (rows.length === 0 && !recruiter) return null;
  return (
    <div className="p-5 max-w-3xl space-y-4">
      <div className="space-y-1">
        <h3 className="text-sm font-semibold text-[var(--hf-main-900)] hf-dark-disabled:text-[var(--hf-white)]">
          Анкета кандидата
        </h3>
        {recruiter && (
          <div className="text-xs text-[var(--hf-main-600)] hf-dark-disabled:text-[color:var(--hf-white-alpha-45)]">
            Рекрутёр:{" "}
            <span className="font-medium text-[var(--hf-main-900)] hf-dark-disabled:text-[var(--hf-white)]">
              {recruiter}
            </span>
          </div>
        )}
      </div>
      {rows.length > 0 && (
        <div className="rounded-lg border border-[color:var(--hf-main-200)] overflow-hidden hf-dark-disabled:border-[color:var(--hf-white-alpha-06)]">
          {rows.map((r, i) => (
            <div
              key={i}
              className="grid grid-cols-1 gap-1 border-b border-[color:var(--hf-main-100)] px-4 py-3 last:border-b-0 sm:grid-cols-[minmax(150px,240px)_1fr] sm:gap-4 hf-dark-disabled:border-[color:var(--hf-white-alpha-05)]"
            >
              <div className="text-xs font-medium text-[var(--hf-main-600)] hf-dark-disabled:text-[color:var(--hf-white-alpha-45)]">
                {r.label}
              </div>
              <div className="whitespace-pre-wrap break-words text-sm text-[var(--hf-main-900)] hf-dark-disabled:text-[var(--hf-white)]">
                {renderAnswer(r.value)}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
});

// ---------- Résumé sources hook ----------
// Загружает файлы кандидата и вычисляет список источников резюме. Один и тот
// же расчёт нужен и панели вкладок (сколько вкладок «Резюме» рисовать), и
// самой вкладке (что показывать) — поэтому вынесен в общий хук.
export function useResumeSources(
  card: KanbanCard,
  refreshKey?: number,
): {
  files: EntityFile[];
  sources: ResumeSource[];
  loading: boolean;
  previewUrls: Record<number, string>;
} {
  const [files, setFiles] = useState<EntityFile[]>([]);
  const [loading, setLoading] = useState(true);
  const [previewUrls, setPreviewUrls] = useState<Record<number, string>>({});
  const fileSource = useContext(EntityFilesContext);

  useEffect(() => {
    setLoading(true);
    fileSource.list(card.id)
      .then((data) => {
        setFiles(data);
        // Generate preview URLs for image files
        data
          .filter((f) => f.mime_type?.startsWith("image/"))
          .forEach(async (f) => {
            try {
              const blob = await fileSource.download(card.id, f.id);
              setPreviewUrls((prev) => ({
                ...prev,
                [f.id]: URL.createObjectURL(blob),
              }));
            } catch {
              /* ignore */
            }
          });
      })
      .catch(() => {})
      .finally(() => setLoading(false));
  }, [card.id, refreshKey, fileSource]);

  const sources: ResumeSource[] = buildResumeSources(
    files,
    card.extra_data as Record<string, unknown> | undefined,
  );

  return { files, sources, loading, previewUrls };
}

// ---------- Текст резюме из формы ----------

/** Резюме, вписанное текстом в форму «Новый кандидат» / «Редактировать». */
function TextResume({ text }: { text: string }) {
  return (
    <div className="pt-[var(--hf-space-xxl)] max-w-[1180px]">
      <div className="rounded-[16px] border border-[color:var(--hf-black-alpha-10)] bg-[var(--hf-white)] px-[var(--hf-space-xxl)] py-[var(--hf-space-xl)] hf-dark-disabled:bg-[var(--hf-white-alpha-04)] hf-dark-disabled:border-[color:var(--hf-white-alpha-08)]">
        <p className="mb-[var(--hf-space-m)] text-[length:var(--hf-fs-xxs)] leading-[var(--hf-lh-secondary)] text-[var(--hf-main-600)] hf-dark-disabled:text-[color:var(--hf-white-alpha-45)]">
          Текст резюме · правится в «Редактировать»
        </p>
        <div className="whitespace-pre-wrap break-words text-[length:var(--hf-fs-s)] leading-[var(--hf-lh-primary)] text-[var(--hf-main-900)] hf-dark-disabled:text-[var(--hf-white)]">
          {text}
        </div>
      </div>
    </div>
  );
}

// ---------- ResumeTab ----------
//
// 30.11.2026 (Мария, «Support ATS»): резюме — ОРИГИНАЛ: загруженный файл или
// то, что расширение забрало с сайта (PDF с hh или скриншот страницы). Новых
// ИИ-резюме сервер не делает («оно кривое»); старые «Профиль_….pdf» остаются
// у кандидатов и показываются (владелец, 30.11.2026). Кнопка одна — «Скачать
// оригинал» для любого формата (раньше у резюме в Word её не было вовсе, только
// «Распечатать»); над старым ИИ-резюме — «Скачать ИИ-резюме».
// «Распечатать» убрана (не нужна), «Открыть источник» тоже — это та же
// ссылка, что «Источник» в шапке карточки.

const ResumeTab = memo(function ResumeTab({
  card,
  activeIndex,
}: {
  card: KanbanCard;
  activeIndex: number;
}) {
  const { files, sources, loading, previewUrls } = useResumeSources(card);
  const fileSource = useContext(EntityFilesContext);

  const resumeFiles = files.filter((f) => f.file_type === "resume");
  const pdfFiles = resumeFiles
    .filter((f) => f.mime_type === "application/pdf")
    .sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));
  const imageFiles = resumeFiles.filter((f) => f.mime_type?.startsWith("image/"));
  const original = originalResumeFile(files);

  const mergedFrom = (
    Array.isArray(
      (card.extra_data as Record<string, unknown> | undefined)?.merged_from,
    )
      ? ((card.extra_data as Record<string, unknown>).merged_from as MergedFrom[])
      : []
  );

  const handleDownload = async (file: EntityFile) => {
    try {
      const blob = await fileSource.download(card.id, file.id);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = file.file_name;
      a.style.display = "none";
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      // Освобождаем URL чуть позже, чтобы Safari/Firefox успели запустить загрузку.
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      console.error("Resume download failed:", err);
      const e = err as Error & { code?: string };
      if (e.code === "file_content_lost") {
        toast.error("Файл утерян на сервере. Перезагрузите резюме кандидата.", {
          duration: 6000,
        });
      } else {
        toast.error("Не удалось скачать файл");
      }
    }
  };

  if (loading) {
    return (
      <div className="space-y-[16px] px-[var(--hf-space-xxl)] py-[24px]">
        <HfSkeletonBlock className="h-[18px] w-[180px] rounded-[var(--hf-radius-xs)]" />
        <HfSkeletonBlock className="h-[720px] w-full rounded-[var(--hf-radius-s)]" />
      </div>
    );
  }

  if (resumeFiles.length === 0) {
    const importedQuestionnaire = getImportedQuestionnaire(card);
    // Ссылка на резюме в ответах анкеты архивного импорта. Если у карточки есть
    // «Источник» в шапке — вторую такую же кнопку не рисуем (Мария, 30.11.2026).
    const externalResume = card.source_url ? null : findExternalResume(card);
    // Текст резюме из формы. Без этой ветки кандидат, созданный вручную с
    // «Текстом резюме», показывал заглушку, хотя текст лежал в карточке
    // (Мария, 15.10.2026).
    const textSource = sources.find(
      (src): src is Extract<ResumeSource, { kind: "text" }> => src.kind === "text",
    );
    const qMainContent = importedQuestionnaire.rows.length > 0 ? (
      <ImportedQuestionnaire card={card} />
    ) : textSource ? (
      <TextResume text={textSource.text} />
    ) : externalResume ? (
      <div className="p-5 max-w-3xl">
        <div className="bg-[var(--hf-white-alpha-02)] border border-[color:var(--hf-white-alpha-06)] rounded-lg p-8 text-center text-sm min-h-[200px] flex flex-col items-center justify-center gap-3">
          <FileText className="w-8 h-8 opacity-40 text-[var(--hf-cyan-600)]" />
          <p className="text-[var(--hf-main-800)] hf-dark-disabled:text-[var(--hf-white)]">
            Внешнее резюме кандидата
          </p>
          <a
            href={externalResume}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-[var(--hf-cyan-600)] text-white hover:bg-[var(--hf-cyan-500)] transition-colors"
          >
            <Eye className="w-4 h-4" /> Открыть на{" "}
            {externalResume.includes("rabota.by") ? "rabota.by" : "hh.ru"}
          </a>
          <p className="text-xs text-[var(--hf-dark-600)] break-all">{externalResume}</p>
        </div>
      </div>
    ) : (
      <div className="p-5 max-w-3xl">
        <div className="bg-[var(--hf-white-alpha-02)] border border-[color:var(--hf-white-alpha-06)] rounded-lg p-8 text-center text-[var(--hf-dark-500)] text-sm min-h-[200px] flex flex-col items-center justify-center gap-2">
          <FileText className="w-8 h-8 opacity-30" />
          <p>Оригинала резюме нет</p>
          <p className="text-xs text-[var(--hf-dark-600)]">
            Загрузите файл кнопкой «Файл» в карточке. Резюме с сайта открывается по
            ссылке «Источник» в шапке. Расширение с версии 2.2 сохраняет оригинал само.
          </p>
        </div>
      </div>
    );
    if (mergedFrom.length === 0) return qMainContent;
    return (
      <div className="flex flex-col lg:flex-row gap-4">
        <div className="flex-1 min-w-0">{qMainContent}</div>
        <div className="flex-1 min-w-0 lg:border-l lg:pl-4 border-[color:var(--hf-main-200)] hf-dark-disabled:border-[color:var(--hf-white-alpha-06)] space-y-4 p-5">
          {mergedFrom.map((m, i) => {
            // Показываем заголовок «Объединено: …» для КАЖДОГО влитого профиля,
            // чтобы при слиянии 3+ не «терялись» голые PDF/CSV-импорты (без строк
            // анкеты и рекрутёра). Если тела нет — заменяем его короткой подписью,
            // но сам контейнер НЕ прячем.
            const mq = getImportedQuestionnaire({ ...card, extra_data: m.extra_data } as KanbanCard);
            const mRecruiter = resolveRecruiter(m.extra_data as Record<string, unknown> | undefined);
            const hasBody = mq.rows.length > 0 || !!mRecruiter;
            return (
              <div key={m.entity_id ?? i}>
                <div className="mb-2 text-xs text-[var(--hf-main-600)] hf-dark-disabled:text-[color:var(--hf-white-alpha-45)]">
                  Объединено:{" "}
                  <span className="font-medium text-[var(--hf-main-900)] hf-dark-disabled:text-[var(--hf-white)]">
                    {m.name || "Кандидат"}
                  </span>
                  {m.merged_by_name ? ` · ${m.merged_by_name}` : ""}
                  {m.merged_at ? ` · ${parseServerDate(m.merged_at).toLocaleString("ru")}` : ""}
                </div>
                {hasBody ? (
                  <ImportedQuestionnaire
                    card={{ ...card, name: m.name || card.name, extra_data: m.extra_data } as KanbanCard}
                  />
                ) : (
                  <div className="text-xs italic text-[var(--hf-main-500)] hf-dark-disabled:text-[color:var(--hf-white-alpha-45)]">
                    Анкета не заполнена (импорт из PDF/файла).
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>
    );
  }

  // Источник резюме выбирается верхними вкладками (по одной на каждое резюме).
  const safeSourceIndex = Math.min(activeIndex, Math.max(0, sources.length - 1));
  const selectedSource = sources[safeSourceIndex];

  // Файловое резюме (PDF / страницы Word / скан / скриншот страницы). Кнопка
  // «Скачать оригинал» отдаёт показанный PDF как есть, а у страниц-картинок —
  // исходный файл, из которого они нарезаны (Word, скан, скриншот).
  const buildFileContent = (pdf: EntityFile | undefined) => {
    const downloadable = pdf || original;
    return (
      <div className="py-hf-l max-w-[1180px]">
        <div className="mb-hf-l flex flex-wrap items-center gap-hf-s">
          {downloadable && (
            <button
              onClick={() => handleDownload(downloadable)}
              className="inline-flex items-center gap-1.5 h-[30px] px-hf-m border border-[color:var(--hf-main-200)] hf-dark-disabled:border-[color:var(--hf-white-alpha-08)] rounded-hf-s text-hf-3xs text-[var(--hf-main-700)] hf-dark-disabled:text-[color:var(--hf-white-alpha-55)] hover:text-[var(--hf-main-900)] hf-dark-disabled:hover:text-[var(--hf-white)] transition-colors"
            >
              <Download className="w-3.5 h-3.5" />{" "}
              {isAiResumeFile(downloadable) ? "Скачать ИИ-резюме" : "Скачать оригинал"}
            </button>
          )}
          {downloadable && (
            <span className="min-w-0 truncate text-hf-3xs text-[var(--hf-main-600)] hf-dark-disabled:text-[color:var(--hf-white-alpha-40)]">
              {downloadable.file_name} · {(downloadable.file_size / 1024).toFixed(0)} КБ
              {downloadable.created_at ? ` · загружено ${formatDateFull(downloadable.created_at)}` : ""}
            </span>
          )}
        </div>
        {pdf ? (
          // #toolbar=0&navpanes=0 — прячем редакторскую панель Chrome PDF-вьюера: чистый просмотр.
          <iframe
            key={pdf.id}
            src={`${fileSource.url(card.id, pdf.id)}#toolbar=0&navpanes=0`}
            title={pdf.file_name}
            className="w-full min-h-[760px] rounded-lg border border-[color:var(--hf-white-alpha-06)] bg-white"
          />
        ) : imageFiles.length > 0 ? (
          <div className="space-y-3">
            {imageFiles.map((f) => (
              <div
                key={f.id}
                className="bg-[var(--hf-white-alpha-02)] border border-[color:var(--hf-white-alpha-06)] rounded-lg overflow-hidden"
              >
                {previewUrls[f.id] ? (
                  <img src={previewUrls[f.id]} alt={f.file_name} className="w-full" />
                ) : (
                  <div className="p-8 text-center text-[var(--hf-dark-500)] text-sm">
                    Загрузка...
                  </div>
                )}
              </div>
            ))}
          </div>
        ) : (
          <div className="bg-[var(--hf-white-alpha-02)] border border-[color:var(--hf-white-alpha-06)] rounded-lg p-8 text-center text-[var(--hf-dark-500)] text-sm">
            Просмотр этого файла недоступен — скачайте оригинал.
          </div>
        )}
      </div>
    );
  };

  if (selectedSource?.kind === "pdf") return buildFileContent(selectedSource.file);
  if (selectedSource?.kind === "text") return <TextResume text={selectedSource.text} />;
  return buildFileContent(selectedSource?.kind === "images" ? undefined : pdfFiles[0]);
});

export default ResumeTab;
