import type { Metadata } from "next";
import Link from "next/link";
import { Activity, ArrowUpRight } from "lucide-react";
import "@fontsource/dm-sans/400.css";
import "@fontsource/dm-sans/500.css";
import "@fontsource/dm-sans/600.css";
import "@fontsource/dm-sans/700.css";
import "@fontsource/instrument-serif/400.css";
import "@fontsource/ibm-plex-mono/400.css";
import "./globals.css";
import { isDemo } from "../lib/catalog";

export const metadata: Metadata = {
  title: "Variant Atlas | ClinVar catalog",
  description: "Explore source-reported public human variants on GRCh38 for research and education.",
  referrer: "no-referrer",
};

export default function Layout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en" data-scroll-behavior="smooth"><body>
    <a className="skip" href="#main">Skip to content</a>
    <header className="topbar"><div className="wrap toprow">
      <Link className="brand" href="/"><span className="brandmark"><Activity size={21} aria-hidden="true"/></span><span>Variant Atlas<small>ClinVar on GRCh38</small></span></Link>
      <nav aria-label="Main navigation"><Link href="/">Catalog</Link><Link href="/annotate/">{isDemo ? "Walkthrough" : "Annotate VCF"}</Link><Link href="/dataset/">Dataset &amp; benchmarks</Link></nav>
      <span className="scope">{isDemo ? "Public subset" : "Local workspace"}</span>
    </div></header>
    <main id="main" className="wrap">{children}</main>
    <footer className="wrap footer"><span>Variant Atlas <span className="footer-divider">/</span> Research and education</span>
      <a href="https://www.ncbi.nlm.nih.gov/clinvar/docs/maintenance_use/" rel="noreferrer">NCBI ClinVar data use <ArrowUpRight size={15} aria-hidden="true"/></a>
    </footer>
  </body></html>;
}
