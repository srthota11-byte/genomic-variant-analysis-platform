"use client";

import { useState } from "react";
import { ArrowUpRight, Database, Gauge } from "lucide-react";
import { asset, dataset, demoManifest, isDemo, number } from "../../lib/catalog";
import { State, useResource } from "../shared";

type Stats = { attempts: number; errors: number; p50_ms: number; p95_ms: number };
type Correct = { cases: number; exact_sets: number; id_fp: number; id_fn: number; rejections_correct?: number; rejections?: number };
type Bench = {
  scope: string; request_count: number; requests_per_run: number; one_client_runs: number; four_client_runs: number;
  cache: string; database_bytes_added: number; batch: Record<string, number>; panel_version: string;
  correctness: Record<string, Record<string, Correct>>;
  latency: Record<string, Record<string, Record<string, { baseline: Stats; indexed: Stats }>>>;
};
const bytes = (value: number) => `${(value / 2 ** 30).toFixed(2)} GiB`;

export default function Page() {
  const data = useResource(dataset, "dataset");
  const manifest = useResource(async () => isDemo ? demoManifest() : undefined, "manifest");
  const measured = useResource<Bench>(async () => {
    const response = await fetch(asset("benchmarks.json"));
    if (!response.ok) throw new Error("Benchmark evidence is unavailable.");
    return response.json();
  }, "benchmarks");
  const [surface, setSurface] = useState("http");
  const [clients, setClients] = useState("1");
  const values = data.data;
  const bench = measured.data;
  return <div className="interior">
    <div className="section-heading"><Database size={23} aria-hidden="true"/><span className="scope">{isDemo ? "Public extract" : "Local workspace"}</span></div>
    <h1>Dataset &amp; benchmarks</h1><p className="subtitle">Input identity, catalog boundaries, and measured search behavior.</p>
    {data.error ? <State title={data.error} error/> : !values ? <State title="Loading provenance…"/> :
      <section className="paper provenance"><h2>Catalog provenance</h2>
        <div className="measure-grid"><div><span>Source records</span><strong>{number.format(values.counts.accepted)}</strong></div>
          <div><span>Normalized alleles</span><strong>{number.format(values.counts.distinct_alleles)}</strong></div>
          <div><span>Variation IDs</span><strong>{number.format(values.counts.distinct_variation_ids)}</strong></div></div>
        <dl className="field-list">
          <div><dt>Scope and source date</dt><dd>{values.scope} · {values.source_date}</dd></div>
          <div><dt>Release ID</dt><dd className="mono">{values.release_id}</dd></div>
          <div><dt>Assembly</dt><dd>{values.assembly?.name} ({values.assembly_accession})</dd></div>
          <div><dt>Source archive</dt><dd><a href={values.source?.url}>{values.source?.filename} <ArrowUpRight size={14} aria-hidden="true"/></a><small className="mono">{values.source?.sha256}</small></dd></div>
          <div><dt>Verified reference FASTA</dt><dd>{values.reference_files?.fasta.filename}<small className="mono">{values.reference_files?.fasta.sha256}</small></dd></div>
          <div><dt>Verified assembly report</dt><dd>{values.reference_files?.report.filename}<small className="mono">{values.reference_files?.report.sha256}</small></dd></div>
          {manifest.data && <><div><dt>Public extract SHA-256</dt><dd className="mono">{manifest.data.sha256}</dd></div>
            <div><dt>Selection rule</dt><dd>{manifest.data.rule} <a href={asset("manifest.json")}>Read the exact extract manifest.</a></dd></div></>}
          {values.counts.scanned != null && <div><dt>Scanned and selected</dt><dd>{number.format(values.counts.scanned)} scanned / {number.format(values.counts.selected)} selected</dd></div>}
          <div><dt>Rejections</dt><dd>{values.scope === "subset" ? "Subset consists of selected eligible records." : Object.entries(values.counts.rejected)
            .map(([reason, count]) => `${reason.replaceAll("_", " ")} (${number.format(count)})`).join(", ") || "None"}</dd></div>
        </dl>
        <p>Supports biallelic SNVs and pure insertions or deletions up to 50 edited bases on nuclear chromosomes 1 through 22, X and Y. Clinical significance is source-reported. This tool serves research and education.</p>
        <p>Public source data are provided by NCBI ClinVar. <a href="https://www.ncbi.nlm.nih.gov/clinvar/docs/maintenance_use/">Data use and attribution <ArrowUpRight size={14} aria-hidden="true"/></a></p>
      </section>}
    {measured.error ? <State title={measured.error} error/> : !bench ? <State title="Loading benchmark evidence…"/> :
      <section className="paper benchmark"><div className="section-heading"><Gauge size={22} aria-hidden="true"/><h2>Measured on the full local catalog</h2></div>
        <p>{number.format(bench.request_count)} timed requests across baseline and indexed configurations. Each run used {bench.requests_per_run} fixed queries. Three warm one-client runs and one warm four-client run per surface and configuration.</p>
        {isDemo && <p className="scope-note">These are prior local PostgreSQL and loopback HTTP measurements. Public extract requests use the browser adapter.</p>}
        <div className="measure-grid"><div><span>Index storage added</span><strong>{bytes(bench.database_bytes_added)}</strong></div>
          <div><span>10,000-hit matcher runtime</span><strong>{Math.round(bench.batch["10000"] * 1000)} ms</strong></div>
          <div><span>One-client indexed filter p95</span><strong>{Math.round(bench.latency.http["1"].filtered.indexed.p95_ms)} ms</strong></div></div>
        <p className="mini">Matcher time is the Phase 2 warm median. Upload, parsing, browser rendering and CSV export are separate. Filtered searches still scan source records in the measured representative plan.</p>
        <div className="table-controls"><label>Measurement surface<select value={surface} onChange={(event) => setSurface(event.target.value)}><option value="http">HTTP</option><option value="postgresql">PostgreSQL</option></select></label>
          <label>Concurrent clients<select value={clients} onChange={(event) => setClients(event.target.value)}><option value="1">1 client</option><option value="4">4 clients</option></select></label></div>
        <div className="table-scroll"><table><caption>Search latency in milliseconds</caption><thead><tr><th scope="col">Query</th><th scope="col">Requests</th><th scope="col">Baseline p50 / p95</th><th scope="col">Indexed p50 / p95</th></tr></thead>
          <tbody>{Object.entries(bench.latency[surface][clients]).map(([name, { baseline, indexed }]) => <tr key={name}>
            <th scope="row">{name.replaceAll("_", " ")}</th><td>{baseline.attempts}</td><td>{baseline.p50_ms.toFixed(2)} / {baseline.p95_ms.toFixed(2)}</td><td>{indexed.p50_ms.toFixed(2)} / {indexed.p95_ms.toFixed(2)}</td></tr>)}</tbody></table></div>
        <h3>Targeted matching panel v{bench.panel_version}</h3><p className="mini">Coverage focuses on exact and shifted alleles, valid misses, and rejection behavior. It does not estimate catalog-wide accuracy.</p>
        <div className="table-scroll"><table><caption>Exact Variation ID sets in the frozen panel</caption><thead><tr><th scope="col">Cases</th><th scope="col">Exact baseline</th><th scope="col">Normalized</th></tr></thead><tbody>
          {Object.entries(bench.correctness).map(([scope, { exact, normalized }]) => <tr key={scope}><th scope="row">{scope === "full" ? "Public alleles" : "Synthetic"}</th>
            <td>{exact.exact_sets} / {exact.cases}</td><td>{normalized.exact_sets} / {normalized.cases}</td></tr>)}</tbody></table></div>
        <p className="mini">{bench.cache}</p>
      </section>}
  </div>;
}
