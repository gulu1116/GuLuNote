import { useLibrary } from "../data/context";
import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api } from "../data/session";
import { MarkdownView } from "../components/MarkdownView";
export function PrintTransfer() {
  const { data } = useLibrary();
  const { id } = useParams();
  const [notes, setNotes] = useState<any[]>();
  const [error, setError] = useState("");
  useEffect(() => {
    void api(`/transfers/${id}/render`)
      .then((r) => setNotes(r.notes))
      .catch((e) => setError(e.message));
  }, [id]);
  return (
    <main className="print-transfer">
      <style>{`@media print { .sidebar,.topbar,.toast,.click-phrase,.copy-code,.sync-status {display:none!important} body, .app-shell,.workspace,.content-panel {background:white!important;color:black!important;display:block!important;margin:0!important;padding:0!important;width:auto!important;overflow:visible!important} .print-transfer{font:12pt/1.65 Ui,sans-serif;color:#111;background:white} .print-transfer h1{font:700 24pt/1.3 Ui,sans-serif;margin:0 0 18pt} .print-transfer h2{font:700 18pt/1.4 Ui,sans-serif} .print-transfer h3{font:700 14pt/1.4 Ui,sans-serif} pre{white-space:pre-wrap;overflow-wrap:anywhere} table{width:100%;table-layout:fixed} th,td{overflow-wrap:anywhere} thead{display:table-header-group} img,svg{max-width:100%;height:auto} .print-note{break-after:page} .print-note:last-child{break-after:auto} }`}</style>
      {!data ? (
        <p>正在读取知识库</p>
      ) : error ? (
        <p role="alert">{error}</p>
      ) : (
        notes?.map((n) => (
          <article className="print-note" key={n.id} data-print-ready="true">
            <h1>{n.title}</h1>
            <MarkdownView body={n.markdown} />
          </article>
        ))
      )}
    </main>
  );
}
