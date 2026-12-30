import type { LibraryScope } from "./operations";

export type Section = "work" | "study" | "life" | "inbox";
export const sectionNames: Record<Section, string> = {
  work: "工作",
  study: "学习",
  life: "生活",
  inbox: "待整理",
};
export type Folder = {
  revision?: string;
  treeRevision?: string;
  libraryEpoch?: string;
  id: string;
  name: string;
  section: Section;
  parentId: string | null;
};
export type Properties = {
  remark?: string | null;
  next_step?: string | null;
};
type NoteMetadata = Properties & {
  note_type?: string | null;
  section: Section;
  folderId: string | null;
  tags: string[];
  pinned: boolean;
  favorite: boolean;
  archivedAt?: string | null;
};
export type NotePatch = Partial<NoteMetadata>;
export type Note = NoteMetadata & {
  displayPath?: string;
  contentInferred?: boolean;
  origin?: import("./edit-session").Origin;
  treeRevision?: string;
  tagIds?: string[];
  id: string;
  libraryEpoch?: string;
  title: string;
  body: string;
  bodyLoaded?: boolean;
  cached?: boolean;
  contentHash?: string;
  excerpt?: string;
  updatedAt: string;
  createdAt: string;
  revision: string | number;
};
export type NoteLink = {
  note_id: string;
  is_broken: boolean;
  reason: "trashed" | "deleted" | "missing" | null;
  archived?: boolean;
};
export type ReminderRule = {
  anchor: "start" | "end" | "fixed";
  minutes: number;
  clock?: string;
  at?: string;
};
export const taskStateLabels = { Doing: "进行中", Todo: "待处理", Done: "已完成" };
type TaskValues = Properties & {
  reminders?: ReminderRule[];
  reminderIds?: string[];
  status?: keyof typeof taskStateLabels;
  taskType?: "todo" | "schedule";
  priority?: "low" | "normal" | "high";
  startAt?: string;
  endAt?: string;
  title: string;
  description: string;
  period: "day" | "week" | "month" | "year" | "none";
  date: string;
  due: string;
};
export type TaskFields = Partial<TaskValues>;
export type Task = TaskValues & {
  scope?: LibraryScope;
  editToken?: string;
  links?: NoteLink[];
  completedAt?: string | null;
  cancelledAt?: string | null;
  cancelReason?: string;
  trashedAt?: string | null;
  eventId?: string;
  createdAt?: string;
  authorizationVersion?: string;
  revision?: string;
  id: string;
  noteId: string;
  done: boolean;
};
export type Version = {
  id: string;
  noteId: string;
  title: string;
  body: string;
  createdAt: string;
};
export type Asset = {
  id: string;
  noteId: string;
  name: string;
  type: string;
  size: number;
  blob?: Blob;
  url?: string;
  createdAt: string;
};
export type Preferences = import("./features").FeaturePreferences & {
  deviceOrigin?: import("./device-settings").DeviceOrigin;
  retentionDays?: number;
  settingsRevision?: string;
  settingsScope?: string;
  fontSize: number;
  readingWidth: number;
  historyLimit: number;
  attachmentLimit: number;
  footnotes: boolean;
  html: boolean;
  toc?: boolean;
  timezone?: string;
  videoExtensions?: string[];
};
export type LibraryData = {
  listingGeneration?: number;
  openedBranches?: string[];
  notes: Note[];
  folders: Folder[];
  tasks: Task[];
  taskScope?: LibraryScope;
  taskCursor?: string | null;
  taskTotal?: number;
  taskListRevision?: string;
  taskPageChanged?: boolean;
  taskCounts?: Record<string, number>;
  versions: Version[];
  assets: Asset[];
  preferences: Preferences;
};
export type Appearance = {
  glassEnabled: boolean;
  backgroundId: "wild" | "forest" | "cloud" | "lake";
  transparency: number;
  colorMode: "light" | "dark" | "system";
  titleAssetId: "fengyue-final";
  subtitleVisible: boolean;
  clickPhraseEnabled: boolean;
  reduceMotion: boolean;
  nextPhraseIndex: number;
};
export type AIContext = {
  today?: string;
  timezone?: string;
  range_start?: string;
  range_end?: string;
  task_summary?: {
    total: number;
    completed: number;
    pending: number;
    cancelled: number;
  };
  notes_available?: number;
  projects_available?: number;
  projects_read?: number;
  extras_read?: number;
  notes_read: number;
  tasks_read: number;
  tasks_available: number;
  pdf: {
    asset_id: string;
    name: string;
    total_pages: number;
    processed_pages: number;
    partial: boolean;
    selected_pages: number[];
  }[];
};
export type QuestionOptions = {
  reviewBeforeSend?: boolean;
  providerId?: string;
  providerRevision?: string;
  mode?: "basic" | "agent";
  workflow?: "general" | "compare" | "decisions" | "weekly";
  includeGlobal?: boolean;
  includeTasks?: boolean;
  pdfIds?: string[];
  taskIds?: string[];
  projectIds?: string[];
  exactMaterials?: boolean;
  pdfPages?: Record<string, number[]>;
  collectionId?: string;
};
export type Evidence = {
  metadata?: { updated_at?: string; partial?: boolean };
  sourceKind?:
    | "note"
    | "pdf"
    | "task"
    | "project"
    | "occasion"
    | "habit"
    | "focus"
    | "clip"
    | "outcome"
    | "area";
  projectId?: string;
  unavailable?: boolean;
  assetId?: string;
  taskId?: string;
  page?: number;
  id: string;
  noteId: string;
  title: string;
  path: string;
  quote: string;
  revision: string | number;
};
export type Answer = {
  requestId?: string;
  sessionId?: string;
  context?: AIContext;
  text: string;
  evidence: Evidence[];
  mock: boolean;
  agentSteps?: number;
};
export const uid = () => {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const h = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
};
// Cache only the formatter for the current zone. A library can cross midnight or change zones.
let dayFormat: { zone: string; formatter: Intl.DateTimeFormat } | undefined;
export function today(timezone = "Asia/Shanghai", at = new Date()) {
  if (Number.isNaN(at.getTime()))
    return at.toLocaleDateString("sv-SE", { timeZone: timezone });
  if (dayFormat?.zone !== timezone)
    dayFormat = {
      zone: timezone,
      formatter: new Intl.DateTimeFormat("sv-SE", { timeZone: timezone }),
    };
  return dayFormat.formatter.format(at);
}
export const defaultPreferences: Preferences = {
  fontSize: 16,
  readingWidth: 760,
  historyLimit: 20,
  attachmentLimit: 5,
  footnotes: false,
  html: false,
  toc: false,
  timezone: "Asia/Shanghai",
  videoExtensions: [".mp4", ".webm"],
};
