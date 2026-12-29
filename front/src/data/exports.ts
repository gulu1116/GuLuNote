import { downloadUrl } from "../lib/export";
import { api, write } from "./session";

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
  const deadline = Date.now() + 120000;
  while (Date.now() < deadline) {
    const j = await api("/jobs/" + job.job_id);
    if (j.state === "succeeded")
      return downloadUrl(
        "/api/v1/transfers/" + job.transfer_id + "/download",
        name,
      );
    if (["failed", "cancelled", "needs_confirmation"].includes(j.state))
      throw Error(j.last_error || "导出失败");
    await new Promise((r) => setTimeout(r, 700));
  }
  throw Error("导出仍在后台处理，请在后台任务完成后下载");
}
