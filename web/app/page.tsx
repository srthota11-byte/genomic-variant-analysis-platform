"use client";

import { Suspense, useState, type FormEvent } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { ArrowDownRight, ArrowLeft, ArrowRight, Database, ScanLine, Search as SearchIcon, SlidersHorizontal } from "lucide-react";
import { contigs, dataset, isDemo, kinds, number, params, search, validate, type Kind, type Query } from "../lib/catalog";
import { Hits, ScopeNote, State, useResource } from "./shared";

const classifications = ["Benign", "Likely_benign", "Uncertain_significance", "Likely_pathogenic",
  "Pathogenic", "Conflicting_classifications_of_pathogenicity"];
const reviews = ["criteria_provided,_single_submitter", "criteria_provided,_multiple_submitters,_no_conflicts",
  "criteria_provided,_conflicting_classifications", "reviewed_by_expert_panel", "practice_guideline",
  "no_assertion_criteria_provided", "no_assertion_provided"];

function queryFrom(url: URLSearchParams): Query {
  if (!url.has("kind")) return { kind: "gene", value: "BRCA1", limit: 8 };
  return {
    kind: url.get("kind") as Kind, value: url.get("value") ?? "", limit: Number(url.get("limit") ?? 8),
    start: url.has("start") ? Number(url.get("start")) : undefined,
    end: url.has("end") ? Number(url.get("end")) : undefined,
    classification: url.get("classification") || undefined, review_status: url.get("review_status") || undefined,
    cursor: url.get("cursor") || undefined, release_id: url.get("release_id") || undefined,
  };
}

function Form({ query, submit }: { query: Query; submit: (query: Query) => void }) {
  const [kind, setKind] = useState<Kind>(query.kind in kinds ? query.kind : "gene");
  const [error, setError] = useState("");
  const aliases = useResource(() => contigs(), "contigs");
  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const val = (name: string) => String(fields.get(name) ?? "").trim();
    const input: Query = {
      kind, value: val("value"), limit: 8,
      start: kind === "coordinate" && val("start") ? Number(val("start")) : undefined,
      end: kind === "coordinate" && val("end") ? Number(val("end")) : undefined,
      classification: val("classification") || undefined, review_status: val("review_status") || undefined,
    };
    try { validate(input); setError(""); submit(input); }
    catch (err) { setError((err as Error).message); }
  }
  return <form onSubmit={onSubmit} className="filter-panel">
    <div className="panel-title"><SearchIcon size={19} aria-hidden="true"/><h2>Find a variant</h2></div>
    <label htmlFor="kind">Search by</label>
    <select id="kind" value={kind} onChange={(e) => setKind(e.target.value as Kind)}>
      {Object.entries(kinds).map(([value, text]) => <option value={value} key={value}>{text}</option>)}
    </select>
    <div key={kind}><label htmlFor="value">{kind === "coordinate" ? "Chromosome or contig" : kinds[kind]}</label>
      <input id="value" name="value" required maxLength={128} defaultValue={query.kind === kind ? query.value : ""}
        placeholder={kind === "gene" ? "e.g. BRCA1" : kind === "coordinate" ? "e.g. chr17" : "Enter an ID"}
        list={kind === "coordinate" ? "contig-list" : undefined} autoComplete="off"/>
      {kind === "coordinate" && <><datalist id="contig-list">{aliases.data?.contigs.map((c) => <option key={c.accession} value={c.chromosome}/>)}</datalist>
        <div className="two-inputs"><span><label htmlFor="start">Start position</label><input id="start" name="start" type="number" min="1" step="1" required defaultValue={query.start}/></span>
          <span><label htmlFor="end">End (optional)</label><input id="end" name="end" type="number" min="1" step="1" defaultValue={query.end}/></span></div>
        <p className="mini">1-based normalized starts, inclusive. Maximum range of 1,000,000 bases.</p></>}
    </div>
    <div className="filter-divider"><SlidersHorizontal size={16} aria-hidden="true"/> Germline filters</div>
    <label htmlFor="classification">Classification</label>
    <select id="classification" name="classification" defaultValue={query.classification ?? ""}>
      <option value="">Any classification</option>{classifications.map((token) => <option value={token} key={token}>{token.replaceAll("_", " ")}</option>)}
      {query.classification && !classifications.includes(query.classification) && <option>{query.classification}</option>}
    </select>
    <label htmlFor="review_status">Review status</label>
    <select id="review_status" name="review_status" defaultValue={query.review_status ?? ""}>
      <option value="">Any review status</option>{reviews.map((token) => <option value={token} key={token}>{token.replaceAll("_", " ")}</option>)}
      {query.review_status && !reviews.includes(query.review_status) && <option>{query.review_status}</option>}
    </select>
    <p className="mini">Filters apply to the same source record as the hit.</p>
    {error && <State title={error} error/>}
    <button type="submit" className="button primary"><SearchIcon size={17} aria-hidden="true"/> Search catalog</button>
  </form>;
}

function Catalog() {
  const url = useSearchParams();
  const router = useRouter();
  const key = url.toString();
  const query = queryFrom(new URLSearchParams(key));
  const release = useResource(dataset, "dataset");
  const [refresh, setRefresh] = useState(0);
  const result = useResource(() => search(query), `${key}/${refresh}`);
  const publish = (next: Query) => router.push(`/?${params(next)}`, { scroll: false });
  const { cursor, ...unpaged } = query;
  return <>
    <section className="hero">
      <div className="hero-copy"><h1>Explore ClinVar<br className="hero-break"/> variants</h1>
        <p>Find public human variants, inspect the original evidence, and see where each allele sits on GRCh38.</p>
        <div className="hero-actions"><a className="button hero-button" href="#catalog">Search the catalog <ArrowDownRight size={19} aria-hidden="true"/></a>
          <Link className="hero-link" href="/dataset/">About this dataset <ArrowRight size={16} aria-hidden="true"/></Link></div></div>
      <div className="hero-graphic" aria-hidden="true"><span/><span/><span/><i/><i/><i/><i/><b/></div>
    </section>
    <div className="release-strip"><ScanLine size={20} aria-hidden="true"/>
      <span><strong>{isDemo ? "Public extract" : "Local catalog"}</strong><small>{release.data?.assembly?.name ?? "GRCh38.p14"}</small></span>
      <span><strong>{release.data ? number.format(release.data.counts.accepted) : "—"}</strong><small>Source records</small></span>
      <span><strong>{release.data?.source_date ?? "—"}</strong><small>ClinVar source release</small></span>
      <Link href="/dataset/"><Database size={17} aria-hidden="true"/> Provenance <ArrowRight size={15} aria-hidden="true"/></Link>
    </div>
    <section id="catalog" className="catalog-grid">
      <Form query={query} key={JSON.stringify(unpaged)} submit={publish}/>
      <div className="results-panel" aria-busy={!result.data && !result.error}>
        <div className="results-heading"><div><h2>Search results</h2><p>{kinds[query.kind] ?? "Search"} <strong>{query.value}</strong></p></div>
          <div className="examples" aria-label="Example genes">{["BRCA1", "TP53", "CFTR"].map((gene) =>
            <Link key={gene} href={`/?kind=gene&value=${gene}&limit=8`} scroll={false}>{gene}</Link>)}</div></div>
        <ScopeNote/>
        {result.error && <><State title={result.error} error/><button className="button secondary" onClick={() => setRefresh(refresh + 1)}>Retry search</button></>}
        {!result.error && !result.data && <State title="Loading catalog records…"/>}
        {result.data && (result.data.hits.length ? <Hits hits={result.data.hits}/> :
          <div className="empty" role="status"><SearchIcon size={28} aria-hidden="true"/><h3>No matching records</h3><p>{isDemo ? "Try another query in this public extract." : "Try a different search value or clear a filter."}</p></div>)}
        {result.data && <div className="paginator">
          {cursor && <Link className="button secondary" href={`/?${params({...unpaged, release_id: result.data.release_id})}`} scroll={false}><ArrowLeft size={16} aria-hidden="true"/> First page</Link>}
          {result.data.next_cursor && <Link className="button secondary" href={`/?${params({...query, cursor: result.data.next_cursor, release_id: result.data.release_id})}`} scroll={false}>Next page <ArrowRight size={16} aria-hidden="true"/></Link>}
        </div>}
      </div>
    </section>
  </>;
}

export default function Page() {
  return <Suspense fallback={<State title="Loading catalog…"/>}><Catalog/></Suspense>;
}
