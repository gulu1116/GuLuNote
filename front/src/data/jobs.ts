import { downloadUrl } from "../lib/export";
import { api, write } from "./session";

type JobStatus = { state: string; phase?: string; last_error?: string | null };
export type JobSummary = JobStatus & {
  id: string;
  type: string;
  created_at: string;
  summary?: string;
  result_url?: string;
  result_json?: { skipped?: string; transfer_id?: string } | null;
};

export const jobActive = (state?: string) =>
  state === "pending" || state === "running" || state === "retry_wait";

export const jobFailed = (state?: string) =>
  state === "failed" || state === "cancelled" || state === "needs_confirmation";

export const transferUrl = (id: string) => `/api/v1/transfers/${id}/download`;

export async function waitForJob(
  id: string,
  options: {
    timeoutMs: number;
    timeoutMessage: string;
    failure: (job: JobStatus) => string;
    progress?: (phase?: string) => void;
    current?: () => boolean;
  },
) {
  const deadline = Date.now() + options.timeoutMs;
  while (Date.now() < deadline) {
    if (options.current && !options.current()) return;
    const job = await api<JobStatus>("/jobs/" + id);
    if (job.state === "succeeded") return;
    if (jobFailed(job.state)) throw Error(options.failure(job));
    options.progress?.(job.phase);
    await new Promise((resolve) => setTimeout(resolve, 700));
  }
  throw Error(options.timeoutMessage);
}

const names = {
  project_zip: "GuLuNote-project.zip",
  folder_zip: "GuLuNote-folder.zip",
  note_markdown: "GuLuNote-export.zip",
  note_pdf: "GuLuNote-export.pdf",
};

export async function exportServer(
  kind: keyof typeof names,
  id: string,
  includeAssets = true,
) {
  const job = await write("/exports", {
    kind,
    target_ids: [id],
    include_assets: includeAssets,
  });
  return downloadTransfer(job, names[kind]);
}

export async function downloadTransfer(
  job: { job_id: string; transfer_id: string },
  name = names.note_markdown,
) {
  await waitForJob(job.job_id, {
    timeoutMs: 120000,
    timeoutMessage: "导出仍在后台处理，请在后台任务完成后下载",
    failure: (job) => job.last_error || "导出失败",
  });
  return downloadUrl(transferUrl(job.transfer_id), name);
}
