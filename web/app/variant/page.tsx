"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ArrowLeft, ArrowRight, ArrowUpRight, Dna, MapPin, Minus, Plus } from "lucide-react";
import { contigs, detail, isDemo, number, params, search, type Allele, type RecordDetail } from "../../lib/catalog";
import { Hits, State, useResource } from "../shared";

const pretty = (value: string | null | undefined) => value == null ? "Missing in source" : value;
const tokenLabels: Record<string, string> = {
  CLNSIG: "Germline classification", CLNREVSTAT: "Review status", CLNSIGCONF: "Conflicting classifications",
  CLNDN: "Condition names", CLNDISDB: "Condition database IDs",
  CLNSIGINCL: "Included classification", CLNDNINCL: "Included conditions", CLNDISDBINCL: "Included condition IDs",
};

function Fields({ fields }: { fields: Record<string, string | null> }) {
  return <dl className="field-list">{Object.entries(fields).map(([key, value]) =>
    <div key={key}><dt>{tokenLabels[key] ?? key}</dt><dd className={value == null ? "muted" : ""}>{pretty(value)}</dd></div>)}</dl>;
}

function Tuple({ title, allele }: { title: string; allele: Allele }) {
  return <div className="tuple"><h3>{title}</h3><div className="mono">{allele.contig}:{number.format(allele.pos)}</div>
    <strong>{allele.ref} <span aria-label="to">→</span> {allele.alt}</strong></div>;
}

function Locus({ record }: { record: RecordDetail }) {
  const [radius, setRadius] = useState(500);
  const { contig, pos } = record.normalized;
  const id = record.provenance.release_id;
  const definitions = useResource(() => contigs(id), id);
  const entry = definitions.data?.contigs.find((value) => value.accession === contig);
  const start = Math.max(1, pos - radius);
  const end = Math.min(entry?.length ?? pos + radius, pos + radius);
  const query = { kind: "coordinate" as const, value: contig, start, end, limit: 6, release_id: id };
  const nearby = useResource(() => search(query), `${contig}/${start}/${end}/${id}`);
  const ticks = Array.from({ length: 5 }, (_, index) => Math.round(start + (end - start) * index / 4));
  return <section className="paper locus" aria-labelledby="locus-title">
    <div className="section-heading"><MapPin size={21} aria-hidden="true"/><h2 id="locus-title">Genomic location</h2></div>
    <p>Chromosome {entry?.chromosome ?? contig} <span className="mono">{contig}</span></p>
    <div className="locus-tools"><button className="button secondary" onClick={() => setRadius(Math.max(50, Math.floor(radius / 5)))} disabled={radius <= 50}><Plus aria-hidden="true" size={18}/> Zoom in</button>
      <button className="button secondary" onClick={() => setRadius(Math.min(499_999, radius * 5))} disabled={radius >= 499_999}><Minus aria-hidden="true" size={18}/> Zoom out</button></div>
    {entry && <div className="whole-chromosome" aria-label={`Chromosome length ${number.format(entry.length)} bases. Selected start ${number.format(pos)}.`} role="img">
      <div className="chrom-track"><span style={{ left: `${100 * (pos - 1) / (entry.length - 1)}%` }}/></div>
      <div className="chrom-labels"><span>1</span><span>{number.format(entry.length)} bp</span></div></div>}
    <div className="ruler" aria-hidden="true">
      <div className="ruler-track"><i style={{ left: `${100 * (pos - start) / Math.max(end - start, 1)}%` }}/></div>
      <div className="ruler-labels">{ticks.map((tick, i) => <span key={i}>{number.format(tick)}</span>)}</div>
    </div>
    <p className="mini" aria-live="polite">Window {number.format(start)} to {number.format(end)} bp, inclusive. Selected start {number.format(pos)} bp.</p>
    <h3>Nearby records</h3>
    {nearby.error ? <State title={nearby.error} error/> : nearby.data ? <Hits hits={nearby.data.hits}/> : <State title="Loading nearby records…"/>}
    <Link className="button secondary" href={`/?${params({...query, limit: 8})}`}>Search this interval <ArrowRight size={16} aria-hidden="true"/></Link>
  </section>;
}

function Variant() {
  const id = useSearchParams().get("id") ?? "";
  const loaded = useResource(() => detail(id), id || "missing record");
  const row = loaded.data;
  return <div className="interior">
    <Link className="back" href="/"><ArrowLeft size={16} aria-hidden="true"/> Back to catalog</Link>
    {loaded.error ? <State title={loaded.error} error/> : !row ? <State title="Loading variant details…"/> : <>
      <div className="section-heading"><Dna size={23} aria-hidden="true"/><span className="scope">{isDemo ? "Public extract" : "Local record"}</span></div>
      <h1>{row.original.vcf_id === "." ? "Source record" : `Variation ${row.original.vcf_id}`}</h1>
      <p className="subtitle">{row.genes.length ? row.genes.map((g) => g.source_symbol).filter((v, i, a) => a.indexOf(v) === i).join(", ") : "No gene reported"} on {row.normalized.contig}</p>
      <div className="tuples"><Tuple title="Original allele" allele={row.original}/><Tuple title="Normalized allele" allele={row.normalized}/></div>
      <div className="detail-grid"><section className="paper"><h2>Germline evidence</h2>
        <Fields fields={{ CLNSIG: row.germline.CLNSIG, CLNREVSTAT: row.germline.CLNREVSTAT, CLNSIGCONF: row.germline.CLNSIGCONF }}/>
        <h3>Reported conditions</h3><p className="mini">Condition and classification strings retain their source structure. The VCF fields do not establish a pairing.</p>
        <Fields fields={row.conditions}/>
        <h3>Contributing germline submissions</h3>
        {row.contributing_submission_accessions.some((link) => link.field === "CLNSIGSCV") ?
          <ul className="link-list">{row.contributing_submission_accessions.filter((link) => link.field === "CLNSIGSCV").map(({ accession }) =>
            <li key={accession}><a href={`https://www.ncbi.nlm.nih.gov/clinvar/?term=${encodeURIComponent(accession)}`} rel="noreferrer">{accession} <ArrowUpRight size={14} aria-hidden="true"/></a></li>)}</ul> : <p className="muted">Missing in source</p>}
        <h3>Containing haplotype or genotype</h3><p className="mini">These source fields describe a variant combination that includes this allele.</p><Fields fields={row.included_germline}/>
      </section><Locus key={row.record_id} record={row}/></div>
      <section className="paper provenance"><h2>Identifiers and provenance</h2><div className="detail-grid">
        <Fields fields={{
          "Assembly": `GRCh38.p14 (${row.provenance.assembly_accession})`,
          "Source date": row.provenance.source_date, "Source record ordinal": String(row.source_ordinal),
          "Release ID": row.provenance.release_id, "Source file": row.provenance.source?.filename,
        }}/>
        <Fields fields={{
          "Variation ID": row.identifiers.filter((i) => i.kind === "variation_id").map((i) => i.value).join(", ") || null,
          "Allele ID": row.identifiers.filter((i) => i.kind === "allele_id").map((i) => i.value).join(", ") || null,
          "dbSNP rsID": row.identifiers.filter((i) => i.kind === "rs").map((i) => `rs${i.value}`).join(", ") || null,
          "Reported genes": row.genes.map((g) => `${g.source_symbol} (${g.gene_id})`).join(", ") || null,
          "Reported HGVS": row.source_info.CLNHGVS,
        }}/>
      </div></section>
    </>}
  </div>;
}

export default function Page() {
  return <Suspense fallback={<State title="Loading variant…"/>}><Variant/></Suspense>;
}
