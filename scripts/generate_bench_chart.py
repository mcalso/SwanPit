#!/usr/bin/env python3
"""Generates docs/benchmarks.svg from measured SwanPit C++20 benchmark results."""

from __future__ import annotations

import os

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
OUT_PATH = os.path.join(REPO_ROOT, "docs", "benchmarks.svg")

SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="960" height="410" viewBox="0 0 960 410" role="img" aria-label="SwanPit C++20 Performance Benchmarks">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#070b12"/>
      <stop offset="100%" stop-color="#0e1522"/>
    </linearGradient>
    <linearGradient id="barGreen" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#059669"/>
      <stop offset="100%" stop-color="#10b981"/>
    </linearGradient>
    <linearGradient id="barCyan" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#0284c7"/>
      <stop offset="100%" stop-color="#38bdf8"/>
    </linearGradient>
    <linearGradient id="barAmber" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#d97706"/>
      <stop offset="100%" stop-color="#f59e0b"/>
    </linearGradient>
    <linearGradient id="barViolet" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#7c3aed"/>
      <stop offset="100%" stop-color="#a78bfa"/>
    </linearGradient>
  </defs>

  <rect width="960" height="410" rx="10" fill="url(#bg)" stroke="#1e2a3b" stroke-width="1.5"/>

  <!-- Header -->
  <text x="32" y="42" fill="#e2e8f0" font-family="JetBrains Mono, SF Mono, Menlo, monospace" font-size="18" font-weight="700" letter-spacing="1.5">SWANPIT C++20 ENGINE BENCHMARKS</text>
  <text x="32" y="64" fill="#7e8fa8" font-family="JetBrains Mono, SF Mono, Menlo, monospace" font-size="11.5">Apple Silicon (arm64) · Clang 17 -O3 -mcpu=native · Single-Writer Sequencer · 0 Heap Allocations on Hot Path</text>

  <!-- KPI Cards Row -->
  <g transform="translate(32, 86)">
    <rect width="212" height="72" rx="6" fill="#0b111b" stroke="#1e2a3b"/>
    <text x="14" y="22" fill="#7e8fa8" font-family="JetBrains Mono, monospace" font-size="10" font-weight="600">PURE L3 MATCHING</text>
    <text x="14" y="50" fill="#10b981" font-family="JetBrains Mono, monospace" font-size="22" font-weight="700">23.23 M/s</text>
    <text x="14" y="65" fill="#94a3b8" font-family="JetBrains Mono, monospace" font-size="10">p50 37ns · p99 49ns</text>
  </g>
  <g transform="translate(260, 86)">
    <rect width="212" height="72" rx="6" fill="#0b111b" stroke="#1e2a3b"/>
    <text x="14" y="22" fill="#7e8fa8" font-family="JetBrains Mono, monospace" font-size="10" font-weight="600">FULL SEQUENCER HOT PATH</text>
    <text x="14" y="50" fill="#38bdf8" font-family="JetBrains Mono, monospace" font-size="22" font-weight="700">4.42 M/s</text>
    <text x="14" y="65" fill="#94a3b8" font-family="JetBrains Mono, monospace" font-size="10">Risk+STP+LiqHeap · p99 386ns</text>
  </g>
  <g transform="translate(488, 86)">
    <rect width="212" height="72" rx="6" fill="#0b111b" stroke="#1e2a3b"/>
    <text x="14" y="22" fill="#7e8fa8" font-family="JetBrains Mono, monospace" font-size="10" font-weight="600">STANDING GUARDRAILS</text>
    <text x="14" y="50" fill="#f59e0b" font-family="JetBrains Mono, monospace" font-size="22" font-weight="700">0.75 μs</text>
    <text x="14" y="65" fill="#94a3b8" font-family="JetBrains Mono, monospace" font-size="10">p99 3.63μs (target &lt;10μs)</text>
  </g>
  <g transform="translate(716, 86)">
    <rect width="212" height="72" rx="6" fill="#0b111b" stroke="#1e2a3b"/>
    <text x="14" y="22" fill="#7e8fa8" font-family="JetBrains Mono, monospace" font-size="10" font-weight="600">POSIX SHM RING IPC</text>
    <text x="14" y="50" fill="#a78bfa" font-family="JetBrains Mono, monospace" font-size="22" font-weight="700">93.39 M/s</text>
    <text x="14" y="65" fill="#94a3b8" font-family="JetBrains Mono, monospace" font-size="10">avg 10.7ns/msg (target &lt;2μs)</text>
  </g>

  <!-- Latency Comparison Bar Panel -->
  <rect x="32" y="180" width="896" height="198" rx="6" fill="#0b111b" stroke="#1e2a3b"/>
  <text x="48" y="204" fill="#cbd5e1" font-family="JetBrains Mono, monospace" font-size="12" font-weight="700">HOT-PATH LATENCY PROFILE (NANOSECONDS — LOWER IS BETTER)</text>

  <!-- Row 1: SHM Broadcast -->
  <text x="48" y="238" fill="#cbd5e1" font-family="JetBrains Mono, monospace" font-size="11">SHM Broadcast Ring (avg)</text>
  <rect x="290" y="225" width="480" height="18" rx="3" fill="#131c2b"/>
  <rect x="290" y="225" width="12" height="18" rx="3" fill="url(#barViolet)"/>
  <text x="782" y="238" fill="#a78bfa" font-family="JetBrains Mono, monospace" font-size="11" font-weight="700">10.7 ns  (187x faster than 2μs target)</text>

  <!-- Row 2: Pure L3 p99 -->
  <text x="48" y="274" fill="#cbd5e1" font-family="JetBrains Mono, monospace" font-size="11">Pure L3 Matching (p99)</text>
  <rect x="290" y="261" width="480" height="18" rx="3" fill="#131c2b"/>
  <rect x="290" y="261" width="24" height="18" rx="3" fill="url(#barGreen)"/>
  <text x="782" y="274" fill="#10b981" font-family="JetBrains Mono, monospace" font-size="11" font-weight="700">49.0 ns  (20x faster than 1μs target)</text>

  <!-- Row 3: Full Sequencer p99 -->
  <text x="48" y="310" fill="#cbd5e1" font-family="JetBrains Mono, monospace" font-size="11">Full Sequencer + Risk (p99)</text>
  <rect x="290" y="297" width="480" height="18" rx="3" fill="#131c2b"/>
  <rect x="290" y="297" width="145" height="18" rx="3" fill="url(#barCyan)"/>
  <text x="782" y="310" fill="#38bdf8" font-family="JetBrains Mono, monospace" font-size="11" font-weight="700">386.0 ns (p999: 708 ns)</text>

  <!-- Row 4: Guardrail p99 -->
  <text x="48" y="346" fill="#cbd5e1" font-family="JetBrains Mono, monospace" font-size="11">Standing Guardrail Exit (p99)</text>
  <rect x="290" y="333" width="480" height="18" rx="3" fill="#131c2b"/>
  <rect x="290" y="333" width="310" height="18" rx="3" fill="url(#barAmber)"/>
  <text x="782" y="346" fill="#f59e0b" font-family="JetBrains Mono, monospace" font-size="11" font-weight="700">3,625 ns (p50: 750 ns · target &lt;10μs)</text>

  <!-- Footer -->
  <text x="32" y="396" fill="#64748b" font-family="JetBrains Mono, monospace" font-size="10">Reproduce locally: make bench   |   Zero-Alloc + ASan/UBSan verified: make test &amp;&amp; make test-asan</text>
</svg>
"""

os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
with open(OUT_PATH, "w", encoding="utf-8") as f:
    f.write(SVG.strip() + "\n")
print(f"Wrote {OUT_PATH}")
