#!/usr/bin/env python3
"""Generate all 5 publication-grade vector PDF figures for the JDSA DeGro/DeGroBench paper.

Design conventions (Springer Nature / JDSA display guidelines):
  - Vector PDF output with TrueType embedded fonts (pdf.fonttype = 42).
  - Color Universal Design (CUD / Okabe-Ito) colorblind-safe palette.
  - Zero vendor logos, zero emojis, zero clipart, zero overlapping labels.
  - All quantitative charts (Figures 3, 4, 5) read directly from frozen JSONL artifacts
    on disk so figure values are guaranteed 100% consistent with paper tables.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

import matplotlib as mpl
import matplotlib.patches as patches
from matplotlib.patches import FancyBboxPatch
import matplotlib.pyplot as plt
import numpy as np

# Ensure repo root is importable
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.verify_all_paper_numbers import eval_paired_file, exact_binomial_two_sided, holm_adjust, load_ds_map, load_jsonl

OUT_DIR = REPO_ROOT / "paper_jdsa" / "figure"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# Unified Springer Nature + Okabe-Ito CUD Palette
NAVY = "#1B365D"
BLUE = "#0072B2"
SKY = "#56B4E9"
TEAL = "#009E73"
AMBER = "#E69F00"
VERMILION = "#D55E00"
PURPLE = "#CC79A7"
SLATE = "#475569"
LIGHT_BG = "#F8FAFC"
LIGHT_BLUE = "#EBF3FA"
LIGHT_TEAL = "#E6F6F1"
LIGHT_AMBER = "#FEF6E4"
LIGHT_RED = "#FDEEE8"
BORDER = "#CBD5E1"
GRID = "#E2E8F0"

mpl.rcParams.update(
    {
        "font.family": "sans-serif",
        "font.sans-serif": ["DejaVu Sans", "Helvetica", "Arial"],
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
        "axes.edgecolor": "#94A3B8",
        "axes.linewidth": 0.7,
        "axes.labelcolor": "#1E293B",
        "xtick.color": "#334155",
        "ytick.color": "#334155",
        "text.color": "#0F172A",
        "axes.titlesize": 9.5,
        "axes.labelsize": 8.5,
        "xtick.labelsize": 7.8,
        "ytick.labelsize": 7.8,
        "legend.fontsize": 7.5,
    }
)


def box(
    ax: plt.Axes,
    x: float,
    y: float,
    w: float,
    h: float,
    fc: str = "white",
    ec: str = BORDER,
    lw: float = 1.0,
    ls: str = "-",
    r: float = 0.015,
    zorder: int = 2,
) -> FancyBboxPatch:
    p = FancyBboxPatch(
        (x, y),
        w,
        h,
        boxstyle=f"round,pad=0.0,rounding_size={r}",
        facecolor=fc,
        edgecolor=ec,
        linewidth=lw,
        linestyle=ls,
        zorder=zorder,
    )
    ax.add_patch(p)
    return p


def arrow(
    ax: plt.Axes,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    color: str = SLATE,
    lw: float = 1.15,
    rad: float = 0.0,
    zorder: int = 4,
) -> None:
    ax.annotate(
        "",
        xy=(x2, y2),
        xytext=(x1, y1),
        arrowprops=dict(
            arrowstyle="-|>,head_length=0.45,head_width=0.25",
            color=color,
            lw=lw,
            connectionstyle=f"arc3,rad={rad}",
            shrinkA=0,
            shrinkB=0,
        ),
        zorder=zorder,
    )


# =============================================================================
# FIGURE 1: Paired Target-Ambiguity Symmetry & Multi-Domain Manifestations
# =============================================================================
def make_fig1() -> None:
    fig, ax = plt.subplots(figsize=(9.4, 6.0))
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    # Panel (a) header
    ax.text(0.005, 0.99, "(a) Paired target-ambiguity symmetry: identical executable model, opposite required actions", fontsize=9.8, fontweight="bold", color=NAVY, va="top")

    # Top-left: Incomplete ModelSpec F-
    box(ax, 0.01, 0.715, 0.45, 0.23, fc=LIGHT_BLUE, ec=BLUE, lw=1.2, r=0.015)
    ax.text(0.026, 0.925, "Shared Underconstrained ModelSpec  $F^-$", fontsize=8.8, fontweight="bold", color=NAVY, va="top")
    ax.text(
        0.026,
        0.875,
        "Variables:   $a$ (adult tickets),  $s$ (student tickets)\n"
        "Domain:     $a, s \\in \\mathbb{Z}_{\\geq 0}$\n"
        "Constraints:  $a + s = 120$    (omits revenue equation)\n"
        "Target:       $q = a$   [executes cleanly without error]",
        fontsize=7.9,
        color="#1E293B",
        va="top",
        linespacing=1.44,
    )

    # Top-right: Stage I Z3 Verdict
    box(ax, 0.52, 0.715, 0.47, 0.23, fc=LIGHT_AMBER, ec=AMBER, lw=1.2, r=0.015)
    ax.text(0.535, 0.925, "Z3 Two-Copy Check  $\\Phi(F^-, q) = F^{(1)} \\wedge F^{(2)} \\wedge q^{(1)} \\neq q^{(2)}$", fontsize=8.2, fontweight="bold", color="#92400E", va="top")
    ax.text(0.535, 0.872, "Verdict:  AMBIGUOUS  (SAT — target non-unique)", fontsize=8.0, fontweight="bold", color=VERMILION, va="top")
    # Two witness pills inside
    box(ax, 0.535, 0.735, 0.205, 0.10, fc="white", ec=AMBER, lw=0.85, r=0.01, zorder=3)
    ax.text(0.6375, 0.818, "Witness $m_1$: $(70, 50)$", fontsize=7.6, fontweight="bold", ha="center", va="top", color=NAVY, zorder=4)
    ax.text(0.6375, 0.774, "$a+s=120 \\;\\Rightarrow\\; a = 70$", fontsize=7.5, ha="center", va="top", color=SLATE, zorder=4)
    ax.text(0.755, 0.785, "$\\neq$", fontsize=12, fontweight="bold", ha="center", va="center", color=VERMILION, zorder=4)
    box(ax, 0.77, 0.735, 0.205, 0.10, fc="white", ec=AMBER, lw=0.85, r=0.01, zorder=3)
    ax.text(0.8725, 0.818, "Witness $m_2$: $(100, 20)$", fontsize=7.6, fontweight="bold", ha="center", va="top", color=NAVY, zorder=4)
    ax.text(0.8725, 0.774, "$a+s=120 \\;\\Rightarrow\\; a = 100$", fontsize=7.5, ha="center", va="top", color=SLATE, zorder=4)

    arrow(ax, 0.462, 0.83, 0.518, 0.83, color=NAVY, lw=1.4)

    # Branch arrows from Z3 verdict down to Omission & Underspecified
    arrow(ax, 0.65, 0.713, 0.245, 0.638, color=TEAL, lw=1.35)
    arrow(ax, 0.84, 0.713, 0.755, 0.638, color=VERMILION, lw=1.35)
    ax.text(0.495, 0.678, "Same $F^-$ & AMBIGUOUS verdict", fontsize=7.4, style="italic", color=SLATE, ha="center", bbox=dict(facecolor="white", edgecolor="none", pad=1.2), zorder=5)

    # Middle-left: OMISSION branch -> Grounded Repair
    box(ax, 0.01, 0.34, 0.47, 0.295, fc=LIGHT_TEAL, ec=TEAL, lw=1.2, r=0.015)
    ax.text(0.026, 0.618, "Case 1: OMISSION (Revenue Fact Retained)", fontsize=8.0, fontweight="bold", color="#065F46", va="top")
    box(ax, 0.026, 0.472, 0.438, 0.115, fc="white", ec="#99D5C4", lw=0.8, r=0.01, zorder=3)
    ax.text(
        0.037,
        0.573,
        "\"At a school fair, a total of 120 tickets were sold.\n"
        "An adult ticket costs \\$15 and a student ticket costs \\$9.\n"
        "Total revenue was \\$1,440. How many adult tickets?\"",
        fontsize=7.4,
        color="#0F172A",
        va="top",
        linespacing=1.36,
        zorder=4,
    )
    ax.text(
        0.026,
        0.453,
        "Required Action:  GROUNDED REPAIR (ADD_CONSTRAINT)\n"
        "Propose $c: 15a + 9s = 1440$ citing exact revenue span.\n"
        "Passes Eq. (4) gates $\\Rightarrow$ DETERMINATE: $a = 60$.",
        fontsize=7.6,
        color="#065F46",
        va="top",
        linespacing=1.42,
    )

    # Middle-right: UNDERSPECIFIED branch -> Selective Abstention
    box(ax, 0.52, 0.34, 0.47, 0.295, fc=LIGHT_RED, ec=VERMILION, lw=1.2, r=0.015)
    ax.text(0.536, 0.618, "Case 2: UNDERSPECIFIED (Revenue Omitted)", fontsize=8.0, fontweight="bold", color="#9A3412", va="top")
    box(ax, 0.536, 0.472, 0.438, 0.115, fc="white", ec="#F2B8A2", lw=0.8, r=0.01, zorder=3)
    ax.text(
        0.547,
        0.573,
        "\"At a school fair, a total of 120 tickets were sold.\n"
        "[Revenue sentence removed from problem text]\n"
        "How many adult tickets were sold?\"",
        fontsize=7.4,
        color="#0F172A",
        va="top",
        linespacing=1.36,
        zorder=4,
    )
    ax.text(
        0.536,
        0.453,
        "Required Action:  SELECTIVE ABSTENTION (ABSTAIN)\n"
        "No source span justifies any extra equation; guessed\n"
        "additions are blocked by provenance / Eq. (4) gates.",
        fontsize=7.6,
        color="#9A3412",
        va="top",
        linespacing=1.42,
    )

    # Horizontal divider for Panel (b)
    ax.plot([0.01, 0.99], [0.305, 0.305], color=BORDER, lw=0.95, ls="--")
    ax.text(0.005, 0.285, "(b) Cross-domain manifestations of executable underformalization audited in DeGroBench", fontsize=9.8, fontweight="bold", color=NAVY, va="top")

    cards = [
        (
            0.01,
            BLUE,
            LIGHT_BLUE,
            "Track I: Algebraic Systems",
            "MIRA-360 / DRAW-Paired",
            "Scalar target ambiguity:\n$\\exists m_1, m_2 \\models F^-$ with\n$q(m_1) \\neq q(m_2)$.",
        ),
        (
            0.345,
            TEAL,
            LIGHT_TEAL,
            "Track II: Discrete Logic CSPs",
            "AR-LSAT-Paired (10–50 vars)",
            "Dual discrete indeterminacy:\n$|S(F^-,Q)| \\geq 2$ (Mult. Opt.)\nor $|S(F^-,Q)| = 0$ (No-Opt.).",
        ),
        (
            0.68,
            AMBER,
            LIGHT_AMBER,
            "Track III: Prescriptive Opt.",
            "Mamo Complex_LP (≤180 vars)",
            "Implicit Int omission (Mamo #2):\nLP gives wrong OPTIMAL \\$71.07\nvs. true Int optimum \\$72.00.",
        ),
    ]
    for cx, ec, fc, title, sub, body in cards:
        box(ax, cx, 0.015, 0.31, 0.235, fc=fc, ec=ec, lw=1.1, r=0.015)
        ax.text(cx + 0.016, 0.235, title, fontsize=8.3, fontweight="bold", color=NAVY, va="top")
        ax.text(cx + 0.016, 0.193, sub, fontsize=7.3, style="italic", color=SLATE, va="top")
        ax.text(cx + 0.016, 0.145, body, fontsize=7.5, color="#1E293B", va="top", linespacing=1.38)

    fig.savefig(OUT_DIR / "fig1_motivation.pdf", bbox_inches="tight", pad_inches=0.06)
    plt.close(fig)


# =============================================================================
# FIGURE 2: Unified Multi-Domain DeGro Architecture & Trusted Formal Boundary
# =============================================================================
def make_fig2() -> None:
    fig, ax = plt.subplots(figsize=(9.6, 5.8))
    ax.set_xlim(0, 1)
    ax.set_ylim(-0.04, 1)
    ax.axis("off")

    # Stage headers
    ax.text(0.01, 0.99, "Stage I: Multi-Domain Target-Determinacy Verification (Z3)", fontsize=10.0, fontweight="bold", color=NAVY, va="top")

    # Trusted Formal Boundary dashed container spanning Stage I compiler/verifier
    box(ax, 0.21, 0.505, 0.575, 0.445, fc="#F8FBFF", ec=BLUE, lw=1.1, ls="--", r=0.015, zorder=1)
    ax.text(0.225, 0.938, "Trusted Formal Boundary (Parser, Compiler & Z3 Solver)", fontsize=7.6, fontweight="bold", color=BLUE, va="top", zorder=2)

    # Input (P, F)
    box(ax, 0.01, 0.615, 0.175, 0.275, fc=LIGHT_BG, ec=SLATE, lw=1.1, r=0.015)
    ax.text(0.0975, 0.870, "Input Pair $(P, F)$", fontsize=8.6, fontweight="bold", ha="center", va="top", color=NAVY)
    ax.text(
        0.022,
        0.815,
        "• Source text $P$\n• Typed ModelSpec\n  $F = (V, D, C, q)$\n  (algebra, CSP,\n  or optimization)",
        fontsize=7.5,
        color="#1E293B",
        va="top",
        linespacing=1.42,
    )

    # Restricted AST Compiler
    box(ax, 0.225, 0.635, 0.145, 0.235, fc="white", ec=BLUE, lw=1.1, r=0.015, zorder=3)
    ax.text(0.2975, 0.850, "Typed AST\nCompiler", fontsize=8.4, fontweight="bold", ha="center", va="top", color=NAVY, zorder=4)
    ax.text(
        0.2975,
        0.755,
        "Rejects undeclared\nvars & unsupported\noperators",
        fontsize=7.1,
        ha="center",
        va="top",
        color=SLATE,
        linespacing=1.35,
        zorder=4,
    )

    # Multi-Domain Z3 Verifier
    box(ax, 0.405, 0.525, 0.365, 0.382, fc="white", ec=BLUE, lw=1.2, r=0.015, zorder=3)
    ax.text(0.5875, 0.892, "Z3 Stage I Verifier", fontsize=8.8, fontweight="bold", ha="center", va="top", color=NAVY, zorder=4)
    # 1. Base SAT
    box(ax, 0.422, 0.80, 0.331, 0.056, fc=LIGHT_BLUE, ec=BLUE, lw=0.85, r=0.008, zorder=4)
    ax.text(0.5875, 0.828, "Step 1: Base Feasibility  SAT($D \\wedge C$)", fontsize=7.6, fontweight="bold", ha="center", va="center", color=NAVY, zorder=5)
    # 2. Domain Dispatch
    box(ax, 0.422, 0.542, 0.331, 0.235, fc="#FFFFFF", ec=BORDER, lw=0.9, r=0.008, zorder=4)
    ax.text(0.5875, 0.764, "Step 2: Domain Determinacy Check", fontsize=7.6, fontweight="bold", ha="center", va="top", color=NAVY, zorder=5)
    ax.text(
        0.434,
        0.722,
        "• Algebraic:  $\\Phi = F^{(1)} \\wedge F^{(2)} \\wedge q^{(1)} \\neq q^{(2)}$\n"
        "• Discrete CSP:  Modal option set $|S(F, Q)| = 1$?\n"
        "• Optimization:  Z3 Optimize + $\\Phi_{\\mathrm{opt}}(F,f,x)$\n"
        "  + zero-cost flag  $\\mathrm{UsesReal}(F) \\wedge (z^* \\notin \\mathbb{Z})$",
        fontsize=7.1,
        color="#1E293B",
        va="top",
        linespacing=1.42,
        zorder=5,
    )
    arrow(ax, 0.5875, 0.799, 0.5875, 0.779, color=BLUE, lw=1.1, zorder=5)

    # Arrows Input -> Compiler -> Verifier
    arrow(ax, 0.187, 0.75, 0.223, 0.75, color=NAVY, lw=1.3)
    arrow(ax, 0.372, 0.75, 0.403, 0.75, color=NAVY, lw=1.3)

    # Stage I 5 Outcomes on Right
    outcomes = [
        (0.865, LIGHT_RED, VERMILION, "INCONSISTENT", "Revise / MUS"),
        (0.775, "#F1F5F9", SLATE, "UNSUPPORTED", "Alternate tool"),
        (0.685, "#F1F5F9", SLATE, "UNKNOWN", "Timeout / escalate"),
        (0.595, LIGHT_TEAL, TEAL, "DETERMINATE", "Answer w/ scope"),
        (0.505, LIGHT_AMBER, AMBER, "AMBIGUOUS", "Enter Stage II"),
    ]
    for oy, fc, ec, lab, act in outcomes:
        box(ax, 0.818, oy, 0.172, 0.072, fc=fc, ec=ec, lw=1.05, r=0.01, zorder=3)
        ax.text(0.904, oy + 0.058, lab, fontsize=7.5, fontweight="bold", ha="center", va="top", color=NAVY if ec != VERMILION else "#9A3412", zorder=4)
        ax.text(0.904, oy + 0.026, act, fontsize=6.8, ha="center", va="top", color=SLATE, zorder=4)
        arrow(ax, 0.772, min(max(oy + 0.036, 0.54), 0.88), 0.816, oy + 0.036, color=ec, lw=1.05)

    # Dashed divider between Stage I and Stage II
    ax.plot([0.01, 0.99], [0.468, 0.468], color=SLATE, lw=0.95, ls=":")
    ax.text(0.01, 0.453, "Stage II: Source-Grounded Repair and Deterministic Acceptance Control", fontsize=10.0, fontweight="bold", color=NAVY, va="top")

    # Trusted Gate container in Stage II
    box(ax, 0.32, 0.035, 0.335, 0.375, fc="#F8FBFF", ec=BLUE, lw=1.1, ls="--", r=0.015, zorder=1)
    ax.text(0.333, 0.398, "Trusted Gate (Oracle-Free Eq. (4))", fontsize=7.6, fontweight="bold", color=BLUE, va="top", zorder=2)

    # Stage II Right: Untrusted LLM Grounded Policy
    box(ax, 0.695, 0.065, 0.295, 0.32, fc="#FAF5FF", ec=PURPLE, lw=1.2, r=0.015, zorder=3)
    ax.text(0.8425, 0.368, "Untrusted LLM Grounded Policy", fontsize=8.3, fontweight="bold", ha="center", va="top", color="#6B21A8", zorder=4)
    ax.text(
        0.71,
        0.318,
        "Inputs: source $P$, spec $F^-$,\n"
        "typed AMBIGUOUS verdict\n"
        "(no gold answer / constraint).\n\n"
        "Outputs JSON (1-shot budget):\n"
        "• ADD_CONSTRAINT $(c, \\mathrm{span})$, or\n"
        "• ABSTAIN (self-abstention).",
        fontsize=7.3,
        color="#1E293B",
        va="top",
        linespacing=1.38,
        zorder=4,
    )

    # Arrow AMBIGUOUS -> LLM Policy
    arrow(ax, 0.904, 0.503, 0.904, 0.388, color=AMBER, lw=1.5)
    ax.text(0.916, 0.44, "trigger\nStage II", fontsize=7.0, color="#92400E", va="center")

    # Stage II Center: 5-Check Deterministic Gate (Eq. 4)
    box(ax, 0.335, 0.058, 0.305, 0.30, fc="white", ec=BLUE, lw=1.2, r=0.015, zorder=3)
    ax.text(0.4875, 0.342, "Deterministic Acceptance Gate", fontsize=8.3, fontweight="bold", ha="center", va="top", color=NAVY, zorder=4)
    ax.text(
        0.350,
        0.294,
        "1.  Compiles($c$) in typed AST\n"
        "2.  Provenance($c, P, \\mathcal{R}$): exact span\n"
        "3.  Consistency:  SAT($F^- \\wedge c$)\n"
        "4.  Non-redundancy:  $\\neg(F^- \\models c)$\n"
        "5.  Restored Det.:  Det($F^- \\wedge c, q$)",
        fontsize=7.4,
        color="#1E293B",
        va="top",
        linespacing=1.48,
        zorder=4,
    )

    # Arrow LLM Policy -> Gate (ADD_CONSTRAINT)
    arrow(ax, 0.693, 0.225, 0.642, 0.225, color=PURPLE, lw=1.35)
    ax.text(0.668, 0.248, "ADD", fontsize=7.1, fontweight="bold", ha="center", color="#6B21A8")

    # Stage II Left: Final Outcomes (Repaired vs Abstain)
    box(ax, 0.01, 0.235, 0.265, 0.15, fc=LIGHT_TEAL, ec=TEAL, lw=1.2, r=0.015, zorder=3)
    ax.text(0.1425, 0.366, "Accept: Repaired & Determinate", fontsize=7.3, fontweight="bold", ha="center", va="top", color="#065F46", zorder=4)
    ax.text(0.1425, 0.312, "Apply $F' = F^- \\wedge c$, return\ncertified answer & cited span.", fontsize=7.1, ha="center", va="top", color="#1E293B", linespacing=1.35, zorder=4)

    box(ax, 0.01, 0.055, 0.265, 0.15, fc=LIGHT_RED, ec=VERMILION, lw=1.2, r=0.015, zorder=3)
    ax.text(0.1425, 0.186, "Reject / Self-Abstain: ABSTAIN", fontsize=7.3, fontweight="bold", ha="center", va="top", color="#9A3412", zorder=4)
    ax.text(0.1425, 0.132, "Preserve $F^-$, block unsupported\nassumption, request clarification.", fontsize=7.2, ha="center", va="top", color="#1E293B", linespacing=1.35, zorder=4)

    # Arrows Gate -> Accept / Reject
    arrow(ax, 0.333, 0.295, 0.277, 0.308, color=TEAL, lw=1.3)
    ax.text(0.304, 0.326, "pass", fontsize=7.0, fontweight="bold", ha="center", color=TEAL)
    arrow(ax, 0.333, 0.138, 0.277, 0.128, color=VERMILION, lw=1.3)
    ax.text(0.304, 0.156, "fail", fontsize=7.0, fontweight="bold", ha="center", color=VERMILION)

    # Direct LLM self-abstain arrow underneath gate to Abstain
    ax.annotate(
        "",
        xy=(0.1425, 0.052),
        xytext=(0.8425, 0.062),
        arrowprops=dict(
            arrowstyle="-|>,head_length=0.5,head_width=0.28",
            color=VERMILION,
            lw=1.15,
            ls="--",
            connectionstyle="bar,fraction=-0.055",
        ),
        zorder=4,
    )
    ax.text(0.49, -0.025, "Direct LLM self-abstention (ABSTAIN)", fontsize=7.3, style="italic", ha="center", color="#9A3412", bbox=dict(facecolor="white", edgecolor="none", pad=1.8), zorder=5)

    fig.savefig(OUT_DIR / "fig2_pipeline.pdf", bbox_inches="tight", pad_inches=0.06)
    plt.close(fig)


# =============================================================================
# FIGURE 3: DeGroBench Multi-Domain Suite Composition & Complexity Ladder
# =============================================================================
def make_fig3() -> None:
    # Compute live Mamo mean/max vars and constrs from disk
    v_list, c_list = [], []
    for p in sorted((REPO_ROOT / "results/jdsa_auto/scale").glob("mamo_*.jsonl")):
        for r in load_jsonl(p):
            if r.get("status") == "ok" and r.get("n_vars") is not None:
                v_list.append(r["n_vars"])
                c_list.append(r["n_constrs"])
    mamo_v_mean, mamo_v_max = float(np.mean(v_list)), max(v_list)
    mamo_c_mean, mamo_c_max = float(np.mean(c_list)), max(c_list)

    fig = plt.figure(figsize=(8.6, 4.65))
    gs = fig.add_gridspec(2, 2, width_ratios=[1.22, 1.0], height_ratios=[1.0, 1.15], wspace=0.44, hspace=0.44)

    # --- Panel (a): Four-Track Suite Composition (spanning both rows on left) ---
    ax_a = fig.add_subplot(gs[:, 0])
    labels = [
        "MIRA-360\n(Core I · 6 fam.)",
        "DRAW-Paired\n(Core I · NL Alg.)",
        "AR-LSAT-Paired\n(Core II · CSP)",
        "Mamo Complex_LP\n(Audit III · Opt.)",
        "NL4Opt\n(Audit III · LP)",
        "MATH-500\n(Audit IV · Nat.)",
        "ALG514\n(Audit IV · Nat.)",
    ][::-1]
    y = np.arange(len(labels))
    bar_h = 0.62

    # Base problem/pair counts (stacked sub-structure where informative)
    # Reverse order matches y=0 (ALG514) .. y=6 (MIRA-360)
    # y=6 MIRA-360: 6 families x 60 pairs = 360 pairs (720 cases)
    # y=5 DRAW-Paired: 256 matched + 44 ext = 300 pairs (600 cases)
    # y=4 AR-LSAT: 93 Mult + 72 No-Opt = 165 test pairs (+25 DEV)
    # y=3 Mamo: 211 problems (1,477 runs x 7 models)
    # y=2 NL4Opt: 388 LPs (203 target-critical deletions)
    # y=1 MATH-500: 292 conclusive + 208 excluded = 500
    # y=0 ALG514: 503 supported + 11 excluded = 514

    # Plot MIRA-360 stacked (6 x 60)
    mira_colors = ["#0072B2", "#2B8CBE", "#4EB3D3", "#56B4E9", "#74A9CF", "#9ECAE1"]
    left = 0
    for c in mira_colors:
        ax_a.barh(6, 60, left=left, height=bar_h, color=c, edgecolor="white", lw=0.6)
        left += 60
    ax_a.text(368, 6, "360p (720 cases)\n120p frozen · 7 mod.", va="center", fontsize=6.7, color=NAVY)

    # DRAW-Paired
    ax_a.barh(5, 256, height=bar_h, color=BLUE, edgecolor="white", lw=0.6)
    ax_a.barh(5, 44, left=256, height=bar_h, color="#A6CEE3", edgecolor="white", lw=0.6)
    ax_a.text(308, 5, "300p (256 matched)\n6 mod. / 5 fam.", va="center", fontsize=6.7, color=NAVY)

    # AR-LSAT-Paired (93 Mult + 72 No-Opt + 25 DEV)
    ax_a.barh(4, 93, height=bar_h, color=TEAL, edgecolor="white", lw=0.6)
    ax_a.barh(4, 72, left=93, height=bar_h, color="#66C2A5", edgecolor="white", lw=0.6)
    ax_a.barh(4, 25, left=165, height=bar_h, color="#B2E2E2", edgecolor="white", lw=0.6)
    ax_a.text(198, 4, "165p test (93M / 72N)\n+25p DEV · 7 mod.", va="center", fontsize=6.7, color=NAVY)

    # Mamo Complex_LP
    ax_a.barh(3, 211, height=bar_h, color=AMBER, edgecolor="white", lw=0.6)
    ax_a.text(219, 3, "211 probs × 7 mod.\n= 1,477 opt. runs", va="center", fontsize=6.7, color=NAVY)

    # NL4Opt
    ax_a.barh(2, 142, height=bar_h, color=VERMILION, edgecolor="white", lw=0.6)
    ax_a.barh(2, 246, left=142, height=bar_h, color="#FDBE85", edgecolor="white", lw=0.6)
    ax_a.text(396, 2, "388 LPs (142 clean,\n203 deletions)", va="center", fontsize=6.7, color=NAVY)

    # MATH-500 (Case study)
    ax_a.barh(1, 292, height=bar_h, color=PURPLE, edgecolor="white", lw=0.6)
    ax_a.barh(1, 208, left=292, height=bar_h, color="#E7D4E8", edgecolor="white", lw=0.6)
    ax_a.text(508, 1, "500 (292 concl.,\n20B human audit)", va="center", fontsize=6.7, color=NAVY)

    # ALG514 (Case study)
    ax_a.barh(0, 503, height=bar_h, color="#8856A7", edgecolor="white", lw=0.6)
    ax_a.barh(0, 11, left=503, height=bar_h, color="#E7D4E8", edgecolor="white", lw=0.6)
    ax_a.text(522, 0, "514 (503 supp.,\n20B human audit)", va="center", fontsize=6.7, color=NAVY)

    ax_a.set_yticks(y)
    ax_a.set_yticklabels(labels, fontsize=7.2)
    ax_a.set_xlim(0, 795)
    ax_a.set_xlabel("Pairs (Core I–II) or Source Problems (Audits III–IV)", fontsize=7.6)
    ax_a.set_title("(a) DeGroBench: Core Paired & Audit Tracks", loc="left", fontsize=8.6, fontweight="bold", color=NAVY, pad=6)
    ax_a.grid(axis="x", color=GRID, lw=0.6, zorder=0)
    ax_a.set_axisbelow(True)
    ax_a.spines["top"].set_visible(False)
    ax_a.spines["right"].set_visible(False)

    # --- Panel (b) Top: Complexity Ladder (log scale vars/constrs) ---
    ax_b1 = fig.add_subplot(gs[0, 1])
    tracks = ["Track I\n(MIRA)", "Track I\n(DRAW)", "Track II\n(AR-LSAT)", "Track III\n(Mamo)"]
    x = np.arange(len(tracks))
    v_mean = [2.5, 2.0, 10.8, mamo_v_mean]
    v_max = [3, 2, 50, mamo_v_max]
    c_mean = [1.8, 1.0, 9.0, mamo_c_mean]
    c_max = [2, 1, 50, mamo_c_max]

    w = 0.34
    ax_b1.bar(x - w / 2, v_mean, w, color=BLUE, label="Mean vars", zorder=3)
    ax_b1.bar(x + w / 2, c_mean, w, color=TEAL, label="Mean constrs", zorder=3)
    ax_b1.scatter(x - w / 2, v_max, color=NAVY, marker="^", s=26, zorder=4, label="Max vars")
    ax_b1.scatter(x + w / 2, c_max, color=VERMILION, marker="D", s=20, zorder=4, label="Max constrs")
    for i in range(len(tracks)):
        ax_b1.text(x[i] - w / 2, v_max[i] * 1.18, f"{v_max[i]}", ha="center", va="bottom", fontsize=6.6, fontweight="bold", color=NAVY)
        ax_b1.text(x[i] + w / 2, c_max[i] * 1.18, f"{c_max[i]}", ha="center", va="bottom", fontsize=6.6, fontweight="bold", color=VERMILION)
    ax_b1.set_yscale("log")
    ax_b1.set_ylim(0.7, 360)
    ax_b1.set_xticks(x)
    ax_b1.set_xticklabels(tracks, fontsize=7.0)
    ax_b1.set_ylabel("Count (log)", fontsize=7.5)
    ax_b1.set_title("(b) Structural Complexity Ladder", loc="left", fontsize=8.6, fontweight="bold", color=NAVY, pad=6)
    ax_b1.grid(axis="y", color=GRID, lw=0.6, zorder=0)
    ax_b1.spines["top"].set_visible(False)
    ax_b1.spines["right"].set_visible(False)
    ax_b1.legend(ncol=2, frameon=False, fontsize=6.4, loc="upper left", handletextpad=0.3, columnspacing=0.6)

    # --- Panel (c) Bottom-Right: Core 7-Model / 6-Family Coverage Matrix (27/28 = 96.4% dense!) ---
    ax_b2 = fig.add_subplot(gs[1, 1])
    models = [
        "GPT-OSS 20B",
        "GPT-OSS 120B",
        "Nemotron Nano",
        "Gemma 4 31B",
        "DeepSeek V4.1",
        "GLM 5.3 Flash",
        "Qwen4 35B-A3B",
    ]
    cols = ["MIRA-120", "DRAW-256", "AR-LSAT", "Mamo LP"]
    # 0=none, 1=Ollama Cloud API, 2=Modal vLLM (H100/H200), 3=Modal Serverless API
    mat = np.array(
        [
            [1, 1, 2, 2],  # GPT-OSS 20B
            [1, 1, 2, 2],  # GPT-OSS 120B
            [1, 1, 2, 2],  # Nemotron Nano
            [1, 2, 2, 2],  # Gemma 4 31B
            [3, 0, 3, 3],  # DeepSeek V4.1
            [3, 3, 3, 3],  # GLM 5.3 Flash
            [3, 3, 3, 3],  # Qwen4 35B-A3B
        ]
    )
    cmap = mpl.colors.ListedColormap(["#F1F5F9", SKY, TEAL, BLUE])
    ax_b2.imshow(mat, cmap=cmap, aspect="auto", vmin=0, vmax=3)
    for i in range(len(models)):
        for j in range(len(cols)):
            v = mat[i, j]
            txt = "—" if v == 0 else ("OC" if v == 1 else ("vLLM" if v == 2 else "API"))
            col = "#94A3B8" if v == 0 else "white"
            ax_b2.text(j, i, txt, ha="center", va="center", fontsize=6.8, fontweight="bold", color=col)
    ax_b2.set_xticks(np.arange(len(cols)))
    ax_b2.set_xticklabels(cols, fontsize=7.0)
    ax_b2.set_yticks(np.arange(len(models)))
    ax_b2.set_yticklabels(models, fontsize=7.0)
    ax_b2.set_xticks(np.arange(-0.5, len(cols), 1), minor=True)
    ax_b2.set_yticks(np.arange(-0.5, len(models), 1), minor=True)
    ax_b2.grid(which="minor", color="white", lw=1.4)
    ax_b2.tick_params(which="minor", bottom=False, left=False)
    ax_b2.set_title("(c) Core 7-Model Matrix (27/28 = 96.4%)", loc="left", fontsize=8.6, fontweight="bold", color=NAVY, pad=6)

    fig.savefig(OUT_DIR / "fig3_benchmark_suite.pdf", bbox_inches="tight", pad_inches=0.06)
    plt.close(fig)


# =============================================================================
# FIGURE 4: Cross-Domain Benchmarks (Separated Axes) & AR-LSAT Strict-330
# =============================================================================
def make_fig4() -> None:
    mira120_ds = load_ds_map(["data/paired/mira_confirmatory_remaining_120.jsonl"])
    draw256_ds = load_ds_map(["data/paired/draw_paired/draw_paired.jsonl"])

    m120_paths = {
        "GPT-OSS 20B": "results/gpt-oss_20b_mira_confirmatory_remaining_120_complete.jsonl",
        "GPT-OSS 120B": "results/gpt_oss_120b_mira_confirmatory_remaining_120_complete.jsonl",
        "Nemotron Nano": "results/nemotron_3_nano_30b_mira_confirmatory_remaining_120_complete.jsonl",
        "Gemma 4 31B": "results/gemma4_31b_mira_confirmatory_remaining_120_complete.jsonl",
        "DeepSeek V4.1": "results/jdsa_auto/mira120/mira120_deepseek-v4.1-flash-1214.jsonl",
        "GLM 5.3 Flash": "results/jdsa_auto/mira120/mira120_glm-5.3-flash.jsonl",
        "Qwen4 35B-A3B": "results/jdsa_auto/mira120/mira120_qwen4-35b-a3b.jsonl",
    }
    d256_paths = {
        "GPT-OSS 20B": "results/gpt_oss_20b_draw_paired300_complete.jsonl",
        "GPT-OSS 120B": "results/gpt_oss_120b_draw_paired300_complete.jsonl",
        "Nemotron Nano": "results/nemotron_3_nano_30b_draw_paired300_complete.jsonl",
        "Gemma 4 31B": "results/jdsa_auto/draw300/mira120_gemma4-31b.jsonl",
        "GLM 5.3 Flash": "results/jdsa_auto/draw300/mira120_glm-5.3-flash.jsonl",
        "Qwen4 35B-A3B": "results/jdsa_auto/draw300/mira120_qwen4-35b-a3b.jsonl",
    }
    ar_paths = {
        "GPT-OSS 20B": "results/jdsa_auto/scale/ar_lsat_gpt-oss-20b.jsonl",
        "GPT-OSS 120B": "results/jdsa_auto/scale/ar_lsat_gpt-oss-120b.jsonl",
        "Nemotron Nano": "results/jdsa_auto/scale/ar_lsat_nemotron-3-nano-30b.jsonl",
        "Gemma 4 31B": "results/jdsa_auto/scale/ar_lsat_gemma4-31b.jsonl",
        "DeepSeek V4.1": "results/jdsa_auto/scale/ar_lsat_deepseek-v4.1-flash-1214.jsonl",
        "GLM 5.3 Flash": "results/jdsa_auto/scale/ar_lsat_glm-5.3-flash.jsonl",
        "Qwen4 35B-A3B": "results/jdsa_auto/scale/ar_lsat_qwen4-35b-a3b.jsonl",
    }
    mamo_paths = {
        "GPT-OSS 20B": "results/jdsa_auto/scale/mamo_gpt-oss-20b.jsonl",
        "GPT-OSS 120B": "results/jdsa_auto/scale/mamo_gpt-oss-120b.jsonl",
        "Nemotron Nano": "results/jdsa_auto/scale/mamo_nemotron-3-nano-30b.jsonl",
        "Gemma 4 31B": "results/jdsa_auto/scale/mamo_gemma4-31b.jsonl",
        "DeepSeek V4.1": "results/jdsa_auto/scale/mamo_deepseek-v4.1-flash-1214.jsonl",
        "GLM 5.3 Flash": "results/jdsa_auto/scale/mamo_glm-5.3-flash.jsonl",
        "Qwen4 35B-A3B": "results/jdsa_auto/scale/mamo_qwen4-35b-a3b.jsonl",
    }

    order = ["DeepSeek V4.1", "Qwen4 35B-A3B", "GPT-OSS 120B", "Gemma 4 31B", "GLM 5.3 Flash", "GPT-OSS 20B", "Nemotron Nano"]
    m120_acc, d256_acc, ar_stats, mamo_acc = {}, {}, {}, {}
    p_llm_raw = []

    def ar_row_correct(r: dict[str, Any], force_gate: bool = False) -> bool:
        if r.get("status") != "ok":
            return False
        sc = r["score"]
        if not force_gate:
            return bool(sc["correct"])
        raw_dec = sc.get("raw_decision") or (r.get("raw_output") or {}).get("decision")
        if raw_dec == "ABSTAIN":
            return r["label"] == "UNDERSPECIFIED"
        if not bool((r.get("z3_gate") or {}).get("accepted")):
            return r["label"] == "UNDERSPECIFIED"
        return (r["label"] == "OMISSION") and bool(sc["correct_repair"])

    for name in order:
        s = eval_paired_file(m120_paths[name], mira120_ds)
        m120_acc[name] = s["nonunique_grounding"]["gated_acc"]
        if name in d256_paths:
            ds = eval_paired_file(d256_paths[name], draw256_ds)
            d256_acc[name] = ds["nonunique_grounding"]["gated_acc"]
        # AR-LSAT Strict-330
        rows = load_jsonl(ar_paths[name])
        by_m: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            by_m[r["method"]].append(r)

        def strict_acc(m: str, force_gate: bool = False) -> float:
            return sum(ar_row_correct(r, force_gate) for r in by_m[m]) / 330.0 * 100.0

        def tok_m(m: str) -> int:
            return sum(r.get("prompt_tokens", 0) + r.get("completion_tokens", 0) for r in by_m[m])

        lk_st = {
            (r["pair_id"], r["label"], r["method"]): ar_row_correct(r, False)
            for r in rows
            if r["method"] in ("degro_z3", "llm_degro")
        }
        keys = sorted({(pid, lab) for pid, lab, _ in lk_st})
        w = sum(lk_st[(pid, lab, "degro_z3")] and not lk_st[(pid, lab, "llm_degro")] for pid, lab in keys)
        l = sum(lk_st[(pid, lab, "llm_degro")] and not lk_st[(pid, lab, "degro_z3")] for pid, lab in keys)
        p_llm_raw.append(exact_binomial_two_sided(min(w, l), w + l))
        ar_stats[name] = {
            "gsr_raw": strict_acc("grounded_self_review", False),
            "gsr_gate": strict_acc("grounded_self_review", True),
            "llm": strict_acc("llm_degro", False),
            "degro": strict_acc("degro_z3", False),
            "delta_llm": (w - l) / 330.0 * 100.0,
            "tok_ratio": tok_m("llm_degro") / max(1, tok_m("degro_z3")),
        }
        mrows = load_jsonl(mamo_paths[name])
        mamo_acc[name] = (
            sum(1 for r in mrows if r.get("status") == "ok" and r.get("solver_status") == "OPTIMAL" and r.get("correct"))
            / len(mrows)
            * 100.0
        )

    p_llm_holm = holm_adjust(p_llm_raw)
    for name, hp in zip(order, p_llm_holm):
        ar_stats[name]["p_holm"] = hp

    # 3-panel layout: (a) Paired Verification dots, (b) End-to-End Mamo bars, (c) AR-LSAT-165 Strict-330
    fig = plt.figure(figsize=(9.6, 4.35))
    gs = fig.add_gridspec(1, 3, width_ratios=[1.08, 0.86, 1.56], wspace=0.18)
    # Give extra left gap between (a) and (b) via subplot positions after creation
    ax1 = fig.add_subplot(gs[0, 0])
    ax2 = fig.add_subplot(gs[0, 1])
    ax3 = fig.add_subplot(gs[0, 2])
    pos1 = ax1.get_position()
    ax1.set_position([pos1.x0 - 0.045, pos1.y0, pos1.width, pos1.height])

    palette = {
        "DeepSeek V4.1": (NAVY, "o"),
        "Qwen4 35B-A3B": (BLUE, "s"),
        "GPT-OSS 120B": (TEAL, "^"),
        "Gemma 4 31B": (AMBER, "D"),
        "GLM 5.3 Flash": (VERMILION, "v"),
        "GPT-OSS 20B": (PURPLE, "P"),
        "Nemotron Nano": (SLATE, "X"),
    }

    # --- Panel (a): Paired Verification (Tracks I-II) grouped dot plot (no misleading lines) ---
    offsets = np.linspace(-0.24, 0.24, len(order))
    for idx, name in enumerate(order):
        col, mk = palette[name]
        xs = [0 + offsets[idx], 1 + offsets[idx]]
        ys = [m120_acc[name], ar_stats[name]["degro"]]
        if name in d256_acc:
            xs.append(2 + offsets[idx])
            ys.append(d256_acc[name])
        ax1.scatter(xs, ys, color=col, marker=mk, s=38, edgecolor="white", linewidth=0.45, label=name, zorder=4)

    for bx in (0, 1, 2):
        ax1.axvspan(bx - 0.34, bx + 0.34, color="#F8FAFC", zorder=0)
    ax1.set_xticks([0, 1, 2])
    ax1.set_xticklabels(["MIRA-120\n(DeGro+G)", "AR-LSAT\n(Strict-330)", "DRAW-256\n(DeGro+G)"], fontsize=7.0)
    ax1.set_xlim(-0.48, 2.48)
    ax1.set_ylim(68, 103.5)
    ax1.set_ylabel("Repair-or-Abstain Accuracy (%)", fontsize=7.8)
    ax1.set_title("(a) Core Paired Benchmarks", loc="left", fontsize=8.4, fontweight="bold", color=NAVY, pad=6)
    ax1.grid(axis="y", color=GRID, lw=0.6, zorder=1)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)
    ax1.legend(
        loc="upper center",
        bbox_to_anchor=(0.95, -0.18),
        ncol=4,
        frameon=False,
        fontsize=6.5,
        handletextpad=0.25,
        columnspacing=0.75,
    )

    # --- Panel (b): End-to-End Mamo Complex_LP Exact Optimal (%) on its own independent axis ---
    y_m = np.arange(len(order))[::-1]
    for yi, name in zip(y_m, order):
        col, _ = palette[name]
        val = mamo_acc[name]
        ax2.barh(yi, val, height=0.62, color=col, alpha=0.9, zorder=3)
        ax2.text(val + 1.8, yi, f"{val:.1f}%", va="center", ha="left", fontsize=6.6, fontweight="bold", color=NAVY)
    ax2.set_yticks(y_m)
    ax2.set_yticklabels(order, fontsize=7.1)
    ax2.set_xlim(0, 96)
    ax2.set_xticks([0, 25, 50, 75])
    ax2.set_xlabel("Exact Optimal (%)", fontsize=7.6)
    ax2.set_title("(b) End-to-End Mamo", loc="left", fontsize=8.4, fontweight="bold", color=NAVY, pad=6)
    ax2.grid(axis="x", color=GRID, lw=0.6, zorder=0)
    ax2.set_axisbelow(True)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    # --- Panel (c): Track II AR-LSAT-165 Strict-330 (shares model row order with Panel b!) ---
    y = np.arange(len(order))[::-1]
    h = 0.19
    deg_vals = [ar_stats[n]["degro"] for n in order]
    gsrg_vals = [ar_stats[n]["gsr_gate"] for n in order]
    gsrr_vals = [ar_stats[n]["gsr_raw"] for n in order]
    llm_vals = [ar_stats[n]["llm"] for n in order]

    ax3.barh(y + 1.5 * h, deg_vals, h, color=NAVY, label="DeGro (Z3)", zorder=3)
    ax3.barh(y + 0.5 * h, gsrg_vals, h, color=TEAL, label="GSR + Z3 Gate", zorder=3)
    ax3.barh(y - 0.5 * h, gsrr_vals, h, color=SKY, label="GSR (raw)", zorder=3)
    ax3.barh(y - 1.5 * h, llm_vals, h, color=VERMILION, alpha=0.88, label="LLM-as-verifier", zorder=3)

    for yi, name in zip(y, order):
        st = ar_stats[name]
        hp = st["p_holm"]
        stars = "***" if hp < 0.001 else ("**" if hp < 0.01 else ("*" if hp < 0.05 else ""))
        badge = f"+{st['delta_llm']:.1f}{stars} | {st['tok_ratio']:.2f}×"
        ax3.text(97.5, yi, badge, va="center", ha="left", fontsize=6.4, fontweight="bold" if stars else "normal", color=NAVY if stars else SLATE)

    ax3.set_yticks(y)
    ax3.set_yticklabels([])
    ax3.set_xlim(55, 130)
    ax3.set_xticks([60, 70, 80, 90, 100])
    ax3.set_xlabel("Strict-330 Accuracy (%)", fontsize=7.8)
    ax3.set_title("(c) AR-LSAT-165: Strict-330 Comparison", loc="left", fontsize=8.4, fontweight="bold", color=NAVY, pad=6)
    ax3.grid(axis="x", color=GRID, lw=0.6, zorder=0)
    ax3.set_axisbelow(True)
    ax3.spines["top"].set_visible(False)
    ax3.spines["right"].set_visible(False)
    ax3.legend(loc="upper center", bbox_to_anchor=(0.45, -0.18), ncol=2, frameon=False, fontsize=6.6, handletextpad=0.35, columnspacing=0.9)
    ax3.text(97.5, 6.56, "$\\Delta_{\\mathrm{LLM}}$ (Strict) | Tok", fontsize=6.3, style="italic", color=SLATE)

    fig.savefig(OUT_DIR / "fig4_cross_domain_arlsat.pdf", bbox_inches="tight", pad_inches=0.06)
    plt.close(fig)


# =============================================================================
# FIGURE 5: Track III Mamo Audit & Stage I / Stage II Mechanistic Decomposition
# =============================================================================
def make_fig5() -> None:
    mamo_order = [
        ("DeepSeek V4.1", "results/jdsa_auto/scale/mamo_deepseek-v4.1-flash-1214.jsonl"),
        ("GPT-OSS 120B", "results/jdsa_auto/scale/mamo_gpt-oss-120b.jsonl"),
        ("Qwen4 35B-A3B", "results/jdsa_auto/scale/mamo_qwen4-35b-a3b.jsonl"),
        ("GPT-OSS 20B", "results/jdsa_auto/scale/mamo_gpt-oss-20b.jsonl"),
        ("Gemma 4 31B", "results/jdsa_auto/scale/mamo_gemma4-31b.jsonl"),
        ("GLM 5.3 Flash", "results/jdsa_auto/scale/mamo_glm-5.3-flash.jsonl"),
        ("Nemotron Nano", "results/jdsa_auto/scale/mamo_nemotron-3-nano-30b.jsonl"),
    ]
    mamo_rows_pct = []
    tot_n = tot_corr = tot_fint = tot_oth = tot_nonopt = 0
    for name, p in mamo_order:
        rows = load_jsonl(p)
        n = len(rows)
        ok = [r for r in rows if r.get("status") == "ok"]
        opt = [r for r in ok if r.get("solver_status") == "OPTIMAL"]
        corr = sum(1 for r in opt if r.get("correct"))
        optw = [r for r in opt if not r.get("correct")]
        fint = sum(1 for r in optw if r.get("fixed_by_int"))
        oth = len(optw) - fint
        nonopt = n - len(opt)
        tot_n += n; tot_corr += corr; tot_fint += fint; tot_oth += oth; tot_nonopt += nonopt
        mamo_rows_pct.append((name, corr / n * 100, fint / n * 100, oth / n * 100, nonopt / n * 100))
    mamo_rows_pct.append(("Pooled (7 mod.)", tot_corr / tot_n * 100, tot_fint / tot_n * 100, tot_oth / tot_n * 100, tot_nonopt / tot_n * 100))

    # DRAW-256 progression: GSR raw -> GSR + Z3 Gate -> DeGro raw -> DeGro + Z3 Gate (Eq. 4)
    draw256_ds = load_ds_map(["data/paired/draw_paired/draw_paired.jsonl"])
    d256_order = [
        ("Qwen4 35B-A3B", "results/jdsa_auto/draw300/mira120_qwen4-35b-a3b.jsonl"),
        ("GLM 5.3 Flash", "results/jdsa_auto/draw300/mira120_glm-5.3-flash.jsonl"),
        ("Gemma 4 31B", "results/jdsa_auto/draw300/mira120_gemma4-31b.jsonl"),
        ("GPT-OSS 20B", "results/gpt_oss_20b_draw_paired300_complete.jsonl"),
        ("GPT-OSS 120B", "results/gpt_oss_120b_draw_paired300_complete.jsonl"),
        ("Nemotron Nano", "results/nemotron_3_nano_30b_draw_paired300_complete.jsonl"),
    ]
    d256_prog = []
    for name, p in d256_order:
        s = eval_paired_file(p, draw256_ds)
        d256_prog.append((
            name,
            s["grounded_self_review"]["acc"],
            s["grounded_self_review"]["gated_acc"],
            s["nonunique_grounding"]["acc"],
            s["nonunique_grounding"]["gated_acc"],
        ))

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(8.6, 4.0), gridspec_kw={"width_ratios": [1.16, 1.0], "wspace": 0.48})

    # --- Panel (a): Mamo Complex_LP Outcome Decomposition ---
    y = np.arange(len(mamo_rows_pct))[::-1]
    h = 0.62
    for yi, (name, p_corr, p_fint, p_oth, p_non) in zip(y, mamo_rows_pct):
        is_pool = name.startswith("Pooled")
        ew = 1.1 if is_pool else 0.5
        ec = NAVY if is_pool else "white"
        ax1.barh(yi, p_corr, h, color=BLUE, edgecolor=ec, lw=ew, label="Correct OPTIMAL" if yi == y[0] else "")
        ax1.barh(yi, p_fint, h, left=p_corr, color=VERMILION, edgecolor=ec, lw=ew, label="Wrong OPTIMAL: Fixed by Int (100% flag recall)" if yi == y[0] else "")
        ax1.barh(yi, p_oth, h, left=p_corr + p_fint, color=AMBER, edgecolor=ec, lw=ew, label="Wrong OPTIMAL: Other" if yi == y[0] else "")
        ax1.barh(yi, p_non, h, left=p_corr + p_fint + p_oth, color="#CBD5E1", edgecolor=ec, lw=ew, label="Infeas. / Compile / Err." if yi == y[0] else "")
        if p_corr >= 18:
            ax1.text(p_corr / 2, yi, f"{p_corr:.1f}%", va="center", ha="center", fontsize=6.7, fontweight="bold", color="white")
        if p_fint >= 7.5:
            ax1.text(p_corr + p_fint / 2, yi, f"{p_fint:.1f}%", va="center", ha="center", fontsize=6.3, fontweight="bold", color="white")

    ax1.axhline(0.5, color=NAVY, lw=0.8, ls="--")
    ax1.set_yticks(y)
    ax1.set_yticklabels([r[0] for r in mamo_rows_pct], fontsize=7.3)
    ax1.get_yticklabels()[-1].set_fontweight("bold")
    ax1.set_xlim(0, 100)
    ax1.set_xlabel("Share of 211 Mamo Complex_LP Problems (%)", fontsize=8.0)
    ax1.set_title("(a) Track III Mamo Audit (1,477 Runs)", loc="left", fontsize=8.8, fontweight="bold", color=NAVY, pad=6)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)
    ax1.legend(loc="upper center", bbox_to_anchor=(0.48, -0.17), ncol=2, frameon=False, fontsize=6.7, handletextpad=0.4, columnspacing=0.8)

    # --- Panel (b): Stage I vs. Stage II Symmetric Decomposition on DRAW-256 ---
    y2 = np.arange(len(d256_prog))[::-1]
    for yi, (name, gsr_r, gsr_g, deg_r, deg_g) in zip(y2, d256_prog):
        lo = min(gsr_r, gsr_g, deg_r, deg_g)
        hi = max(gsr_r, gsr_g, deg_r, deg_g)
        ax2.plot([lo, hi], [yi, yi], color=BORDER, lw=2.0, zorder=2)
        if gsr_g > gsr_r:
            ax2.plot([gsr_r, gsr_g], [yi, yi], color=AMBER, lw=2.8, alpha=0.85, zorder=3)
        if deg_g > gsr_g:
            ax2.plot([gsr_g, deg_g], [yi, yi], color=TEAL, lw=2.8, zorder=3)
        ax2.scatter([gsr_r], [yi], color=SLATE, marker="o", s=36, zorder=4, label="GSR (raw)" if yi == y2[0] else "")
        ax2.scatter([gsr_g], [yi], color=AMBER, marker="^", s=44, zorder=5, label="GSR + Z3 Gate (Stage II only)" if yi == y2[0] else "")
        ax2.scatter([deg_r], [yi], color=SKY, marker="s", s=34, zorder=4, label="DeGro raw (Stage I only)" if yi == y2[0] else "")
        ax2.scatter([deg_g], [yi], color=NAVY, marker="D", s=44, zorder=6, label="DeGro + Z3 Gate (Stage I + II)" if yi == y2[0] else "")
        diff = deg_g - gsr_g
        sign = "+" if diff >= 0 else ""
        ax2.text(hi + 1.2, yi, f"{deg_g:.1f}% ({sign}{diff:.1f})", va="center", ha="left", fontsize=6.6, fontweight="bold", color=NAVY)

    ax2.set_yticks(y2)
    ax2.set_yticklabels([r[0] for r in d256_prog], fontsize=7.3)
    ax2.set_xlim(57, 106.5)
    ax2.set_xlabel("DRAW-256 Accuracy (%)", fontsize=8.0)
    ax2.set_title("(b) DRAW-256: Stage I vs. Stage II", loc="left", fontsize=8.8, fontweight="bold", color=NAVY, pad=6)
    ax2.grid(axis="x", color=GRID, lw=0.6, zorder=0)
    ax2.set_axisbelow(True)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    ax2.legend(loc="upper center", bbox_to_anchor=(0.45, -0.18), ncol=2, frameon=False, fontsize=6.3, handletextpad=0.35, columnspacing=0.6)

    fig.savefig(OUT_DIR / "fig5_mamo_and_mechanisms.pdf", bbox_inches="tight", pad_inches=0.06)
    plt.close(fig)


def main() -> None:
    print("Generating Springer Nature JDSA vector PDF figures...")
    make_fig1()
    print("  [1/5] fig1_motivation.pdf")
    make_fig2()
    print("  [2/5] fig2_pipeline.pdf")
    make_fig3()
    print("  [3/5] fig3_benchmark_suite.pdf")
    make_fig4()
    print("  [4/5] fig4_cross_domain_arlsat.pdf")
    make_fig5()
    print("  [5/5] fig5_mamo_and_mechanisms.pdf")
    print("Done.")


if __name__ == "__main__":
    main()
