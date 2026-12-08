"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { AlertCircle, ArrowRight, Database, LoaderCircle } from "lucide-react";
import { isDemo, number, type Hit } from "../lib/catalog";

export function useResource<T>(load: () => Promise<T>, key: string) {
  const [state, set] = useState<{ key: string; data?: T; error?: string }>({ key: "" });
  useEffect(() => {
    let current = true;
    load().then((data) => { if (current) set({ key, data }); },
      (error: Error) => { if (current) set({ key, error: error.message }); });
    return () => { current = false; };
    // The resource identity includes every input used by load.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return state.key === key ? state : { key };
}

export function State({ title, error }: { title: string; error?: boolean }) {
  return <div className={`state ${error ? "state-error" : ""}`} role={error ? "alert" : "status"}>
    {error ? <AlertCircle size={18} aria-hidden="true"/> : <LoaderCircle size={18} aria-hidden="true"/>}{title}
  </div>;
}

export function ScopeNote() {
  return <p className="scope-note"><Database size={16} aria-hidden="true"/>
    {isDemo ? "Searches and misses apply to the public extract." : "Searches use the active local ClinVar snapshot."}
  </p>;
}

export function Hits({ hits }: { hits: Hit[] }) {
  return <ul className="hits">{hits.map((hit) => <li key={hit.record_id}>
    <Link className="hit" href={`/variant/?id=${encodeURIComponent(hit.record_id)}`}>
      <span><span className="hit-id">{hit.vcf_id === "." ? "Source record" : `Variation ${hit.vcf_id}`}</span>
        <span className="hit-locus">{hit.contig} <span aria-hidden="true">/</span> {number.format(hit.pos)}</span></span>
      <code className="allele-chip">{hit.ref} <span aria-hidden="true">→</span><span className="sr-only"> to </span> {hit.alt}</code>
      <ArrowRight size={19} aria-hidden="true"/>
    </Link>
  </li>)}</ul>;
}
