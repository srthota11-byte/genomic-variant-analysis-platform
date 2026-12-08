import type { AnnotationResult } from "./catalog";

const safe = (value: unknown) => {
  let text = String(value ?? "");
  // Spreadsheet programs can ignore leading whitespace and control characters.
  if (/^[\p{C}\p{Z}\s]*[=+\-@＝＋－＠]/u.test(text) || /^[\t\r\n]/.test(text)) text = "'" + text;
  return `"${text.replaceAll('"', '""')}"`;
};

export function makeCsv(result: AnnotationResult) {
  const header = ["source_line", "original_chrom", "original_pos", "original_vcf_id", "original_ref", "original_alt",
    "normalized_contig", "normalized_pos", "normalized_ref", "normalized_alt", "outcome", "reason",
    "hit_index", "variation_ids_json", "record_id", "release_id", "assembly_accession", "release_scope", "source_date"];
  const rows = result.results.flatMap((row) => (row.matches.length ? row.matches : [null]).map((hit, index) => [
    row.original.source_line, row.original.contig, row.original.pos, row.original.vcf_id, row.original.ref, row.original.alt,
    row.normalized?.contig, row.normalized?.pos, row.normalized?.ref, row.normalized?.alt, row.status, row.reason,
    hit ? index + 1 : null, hit ? JSON.stringify(hit.variation_ids) : "[]", hit?.record_id,
    result.release_id, result.assembly_accession, result.scope, result.source_date,
  ]));
  return [header, ...rows].map((row) => row.map(safe).join(",")).join("\r\n") + "\r\n";
}

export function download(result: AnnotationResult) {
  const url = URL.createObjectURL(new Blob([makeCsv(result)], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "clinvar-annotation.csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
