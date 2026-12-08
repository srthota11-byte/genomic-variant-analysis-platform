"use client";

import { useRef, useState, type FormEvent } from "react";
import Link from "next/link";
import { ArrowDownToLine, ArrowRight, FileCheck2, FileUp } from "lucide-react";
import { annotate, asset, dataset, isDemo, number, walkthrough, type AnnotationResult } from "../../lib/catalog";
import { download } from "../../lib/csv";
import { State, useResource } from "../shared";

const labels: Record<string, string> = {
  matched: "Matched", valid_miss: "Valid miss", unsupported: "Unsupported",
  malformed: "Malformed row", ref_mismatch: "REF mismatch", assembly_mismatch: "Assembly mismatch",
};

function AnnotationRows({ result }: { result: AnnotationResult }) {
  const [page, setPage] = useState(0);
  const size = 50;
  const counts: Record<string, number> = {};
  result.results.forEach((row) => { counts[row.status] = (counts[row.status] ?? 0) + 1; });
  const rows = result.results.slice(page * size, (page + 1) * size);
  return <section className="paper annotation-results" aria-labelledby="annotation-results">
    <div className="results-heading"><div><h2 id="annotation-results">Annotation results</h2>
      <p>{number.format(result.results.length)} input rows in the {result.scope === "subset" ? "public extract walkthrough" : `local ${result.scope} snapshot`}.</p></div>
      <button className="button secondary" onClick={() => download(result)}><ArrowDownToLine size={17} aria-hidden="true"/> Export CSV</button></div>
    <div className="status-counts" aria-label="Outcome counts">{Object.entries(counts).map(([status, count]) =>
      <span key={status} className={`result-status ${status}`}>{labels[status] ?? status} {number.format(count)}</span>)}</div>
    <ul className="annotated-list">{rows.map((row) => <li key={row.item}>
      <div className="annotated-main"><span className="mono">Line {row.original.source_line}</span>
        <span className={`result-status ${row.status}`}>{labels[row.status] ?? row.status}</span></div>
      <dl className="compact-fields"><div><dt>Original</dt><dd>{row.original.contig || "—"}:{row.original.pos || "—"} {row.original.ref || "—"} → {row.original.alt || "—"}</dd></div>
        <div><dt>Normalized</dt><dd>{row.normalized ? `${row.normalized.contig}:${row.normalized.pos} ${row.normalized.ref} → ${row.normalized.alt}` : "—"}</dd></div>
        {row.reason && <div><dt>Reason</dt><dd>{row.reason.replaceAll("_", " ")}</dd></div>}</dl>
      {row.matches.length > 0 && <ul className="link-list">{row.matches.map((hit) =>
        <li key={hit.record_id}><Link href={`/variant/?id=${encodeURIComponent(hit.record_id)}`}>
          {hit.variation_ids.length ? `Variation ${hit.variation_ids.join(", ")}` : "Source record details"} <ArrowRight size={15} aria-hidden="true"/></Link></li>)}</ul>}
    </li>)}</ul>
    {result.results.length > size && <div className="paginator"><button className="button secondary" disabled={!page} onClick={() => setPage(page - 1)}>Previous rows</button>
      <span aria-live="polite">Page {page + 1} of {Math.ceil(result.results.length / size)}</span>
      <button className="button secondary" disabled={(page + 1) * size >= result.results.length} onClick={() => setPage(page + 1)}>Next rows</button></div>}
    <p className="mini">CSV has one line per source-row hit, or one line for an input without hits. Variation IDs are encoded as a JSON array in each hit.</p>
  </section>;
}

export default function Page() {
  const metadata = useResource(dataset, "dataset");
  const [result, setResult] = useState<AnnotationResult>();
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [run, setRun] = useState(0);
  const file = useRef<HTMLInputElement>(null);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const selected = file.current?.files?.[0];
    setError(""); setPending(true); setResult(undefined);
    try {
      if (isDemo) setResult(await walkthrough());
      else {
        if (!selected || !metadata.data) throw new Error("Select a VCF file and an available catalog.");
        if (selected.size > 5 * 1024 * 1024) throw new Error("The file exceeds 5 MiB.");
        setResult(await annotate(selected, metadata.data.release_id));
        if (file.current) file.current.value = "";
      }
      setRun(run + 1);
    } catch (err) { setError((err as Error).message); }
    finally { setPending(false); }
  }
  return <div className="interior">
    <div className="section-heading"><FileCheck2 size={23} aria-hidden="true"/><span className="scope">{isDemo ? "Public extract" : "Local workspace"}</span></div>
    <h1>{isDemo ? "VCF walkthrough" : "Annotate a VCF"}</h1>
    <p className="subtitle">{isDemo ? "Review precomputed results from a seven-row example checked against the displayed subset." : "Match a sites-only VCF against the local ClinVar snapshot on GRCh38."}</p>
    <form className="paper upload-panel" onSubmit={submit}>
      {isDemo ? <><h2>Example annotation</h2><p>Includes an exact hit, shifted indels, a valid miss, a REF mismatch, and unsupported or malformed input.</p>
        <div className="hero-actions"><button className="button primary" disabled={pending}><FileCheck2 size={17} aria-hidden="true"/> Run example</button>
          <a className="button secondary" href={asset("example.vcf")} download><ArrowDownToLine size={17} aria-hidden="true"/> Download example VCF</a></div></>
        : <><h2>Select a local file</h2><label htmlFor="assembly">Input assembly</label>
          <select id="assembly" required defaultValue=""><option value="" disabled>Select assembly</option><option value="GRCh38">GRCh38 (p14 reference)</option></select>
          <label htmlFor="vcf">Sites-only VCF file</label><input ref={file} type="file" id="vcf" accept=".vcf,text/plain,application/vcf" required/>
          <p className="mini">Plain UTF-8 VCF 4.1 or 4.2. Up to 5 MiB and 10,000 data rows. Files are processed locally and released after the request.</p>
          <button className="button primary" disabled={pending || !metadata.data?.annotation_enabled}><FileUp size={17} aria-hidden="true"/> Annotate VCF</button>
          {metadata.data && !metadata.data.annotation_enabled && <State error title="Local upload is disabled in the API configuration."/>}
          {metadata.error && <State error title={metadata.error}/>}</>}
      {error && <State title={error} error/>}
      {pending && <State title="Preparing annotation results…"/>}
    </form>
    {result && <AnnotationRows key={run} result={result}/>}
  </div>;
}
