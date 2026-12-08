export const isDemo = process.env.NEXT_PUBLIC_GVAP_MODE === "demo";
export const base = process.env.NEXT_PUBLIC_BASE_PATH || "";
const api = process.env.NEXT_PUBLIC_GVAP_API || "http://127.0.0.1:8000";
export const asset = (name: string) => `${base}/demo/${name}`;

export const kinds = {
  gene: "Gene symbol", variation_id: "Variation ID", allele_id: "Allele ID",
  rs: "rsID", coordinate: "Location",
};
export type Kind = keyof typeof kinds;
export type Query = {
  kind: Kind; value: string; start?: number; end?: number; limit: number;
  classification?: string; review_status?: string; cursor?: string; release_id?: string;
};
export type Allele = { contig: string; pos: number; ref: string; alt: string };
export type Hit = Allele & { ordinal: number; vcf_id: string; record_id: string };
export type AnnotationFields = Record<string, string | null>;
export type Source = { url: string; filename: string; sha256: string; md5: string };
export type Dataset = {
  release_id: string; source_date: string; scope: string; annotation_enabled: boolean;
  assembly_accession: string; assembly: { name: string }; source: Source;
  reference_files: { fasta: Source; report: Source };
  supported_types: string[]; maximum_indel_bases: number;
  counts: { accepted: number; selected: number; scanned: number | null; distinct_alleles: number; distinct_variation_ids: number; rejected: Record<string, number> };
};
export type Contig = { chromosome: string; accession: string; length: number; aliases: string[] };
export type Contigs = { release_id: string; contigs: Contig[] };
export type RecordDetail = {
  record_id: string; source_ordinal: number; original: Allele & { vcf_id: string }; normalized: Allele;
  identifiers: { kind: string; value: string }[]; genes: { gene_id: string; source_symbol: string }[];
  germline: AnnotationFields; conditions: AnnotationFields; included_germline: AnnotationFields;
  contributing_submission_accessions: { accession: string; field: string }[];
  source_info: AnnotationFields;
  provenance: {
    release_id: string; source: Source; scope: string; source_date: string;
    reference_files: Dataset["reference_files"]; assembly_accession: string;
    info_definitions: AnnotationFields;
  };
};
export type SearchPage = { release_id: string; hits: Hit[]; next_cursor: string | null };
export type Row = {
  item: number; status: string; reason: string | null; normalized?: Allele;
  original: { source_line: number; contig: string; pos: string; ref: string; alt: string; vcf_id: string };
  matches: { record_id: string; variation_ids: string[] }[];
};
export type AnnotationResult = {
  release_id: string; assembly_accession: string; source_date: string; scope: string; results: Row[];
};
export type DemoManifest = { sha256: string; records: number; source_sha256: string; rule: string;
  genes_first_18_each: string[]; chromosomes_first_8_each: string[]; release_id: string };
type Subset = {
  metadata: Dataset; records: Omit<RecordDetail, "provenance">[]; contigs: Contig[];
  info_definitions: AnnotationFields;
};

async function json<T>(url: string, init?: RequestInit): Promise<T> {
  let response;
  try { response = await fetch(url, { cache: "no-store", ...init }); }
  catch { throw new Error("Could not reach the data service. Check the local setup and try again."); }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : `The data service returned ${response.status}.`);
  }
  return response.json() as Promise<T>;
}
let demoData: Promise<Subset> | undefined;
function subset() {
  demoData ??= json<Subset>(asset("subset.json")).catch((error) => { demoData = undefined; throw error; });
  return demoData;
}
export const demoManifest = () => json<DemoManifest>(asset("manifest.json"));
export const walkthrough = () => json<AnnotationResult>(asset("walkthrough.json"));
export const dataset = () => isDemo ? subset().then((value) => value.metadata) : json<Dataset>(`${api}/v1/dataset`);
export const contigs = (release?: string) => isDemo
  ? subset().then((value) => ({ release_id: value.metadata.release_id, contigs: value.contigs }))
  : json<Contigs>(`${api}/v1/contigs${release ? `?release_id=${encodeURIComponent(release)}` : ""}`);

export function params(query: Query) {
  const result = new URLSearchParams();
  Object.entries(query).forEach(([key, value]) => {
    if (value !== undefined && value !== "") result.set(key, String(value));
  });
  return result;
}

export function validate(query: Query) {
  if (!(query.kind in kinds) || !query.value || query.value.length > 128) throw new Error("Enter a search value.");
  if (!Number.isInteger(query.limit) || query.limit < 1 || query.limit > 100) throw new Error("Choose a page size between 1 and 100.");
  if (query.kind === "coordinate") {
    if (!Number.isSafeInteger(query.start) || (query.start ?? 0) < 1)
      throw new Error("Enter a positive, 1-based start position.");
    const end = query.end ?? query.start!;
    if (!Number.isSafeInteger(end) || end < query.start! || end - query.start! >= 1_000_000)
      throw new Error("Use an inclusive interval of at most one million bases.");
  } else if (query.kind !== "gene" && !(query.kind === "rs" ? /^(rs)?[0-9]+$/i : /^[0-9]+$/).test(query.value)) {
    throw new Error("Enter a numeric identifier. An rs prefix is allowed for rsID.");
  }
}

export async function search(query: Query): Promise<SearchPage> {
  validate(query);
  if (!isDemo) return json<SearchPage>(`${api}/v1/search?${params(query)}`);
  const data = await subset();
  const { cursor, release_id, ...rest } = query;
  const signature = params(rest).toString();
  const release = data.metadata.release_id;
  if (release_id && release_id !== release) throw new Error("That release does not exist in the public extract.");
  let after = 0;
  if (cursor) {
    const split = cursor.indexOf(":");
    after = Number(cursor.slice(0, split));
    if (split < 1 || !Number.isSafeInteger(after) || after < 1 || cursor.slice(split + 1) !== signature)
      throw new Error("This page cursor does not belong to the search.");
  }
  const target = data.contigs.find((c) => c.aliases.includes(query.value));
  if (query.kind === "coordinate" && (!target || (query.end ?? query.start!) > target.length))
    throw new Error("Use a supported contig and a position within its bounds.");
  const value = query.kind === "rs" ? query.value.toLowerCase().replace(/^rs/, "") : query.value;
  const found = data.records.filter((record) => {
    if (record.source_ordinal <= after) return false;
    const { pos, contig } = record.normalized;
    const matches = query.kind === "coordinate"
      ? contig === target?.accession && pos >= query.start! && pos <= (query.end ?? query.start!)
      : query.kind === "gene"
        ? record.genes.some((g) => g.source_symbol.toLowerCase() === value.toLowerCase())
        : record.identifiers.some((i) => i.kind === query.kind && i.value === value);
    const direct = record.germline.CLNSIG;
    return matches && (!query.classification || direct === query.classification || direct?.split("|").includes(query.classification))
      && (!query.review_status || record.germline.CLNREVSTAT === query.review_status);
  });
  const hits = found.slice(0, query.limit).map((row) => ({
    ...row.normalized, ordinal: row.source_ordinal, vcf_id: row.original.vcf_id, record_id: row.record_id,
  }));
  return { release_id: release, hits, next_cursor: found.length > hits.length ? `${hits.at(-1)!.ordinal}:${signature}` : null };
}

export async function detail(id: string): Promise<RecordDetail> {
  if (!/^[a-f0-9]{64}:[1-9][0-9]{0,18}$/.test(id)) throw new Error("Enter a valid release-scoped record identifier.");
  if (!isDemo) return json<RecordDetail>(`${api}/v1/records/${encodeURIComponent(id)}`);
  const { metadata, records, info_definitions } = await subset();
  const row = records.find((record) => record.record_id === id);
  if (!row) throw new Error("This record is outside the public extract.");
  return { ...row, provenance: {
    release_id: metadata.release_id, scope: metadata.scope, source: metadata.source,
    source_date: metadata.source_date, reference_files: metadata.reference_files,
    assembly_accession: metadata.assembly_accession, info_definitions,
  } };
}

export async function annotate(file: File, release: string) {
  if (isDemo) throw new Error("Use the precomputed public walkthrough.");
  return json<AnnotationResult>(`${api}/v1/annotate`, {
    method: "POST", headers: {
      "Content-Type": "application/vcf", "X-GVAP-Assembly": "GRCh38", "X-GVAP-Release": release,
    }, body: file,
  });
}

export const number = new Intl.NumberFormat("en-US");
