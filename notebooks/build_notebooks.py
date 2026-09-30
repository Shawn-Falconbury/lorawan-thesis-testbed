#!/usr/bin/env python3
"""Generate the two Phase 3 notebooks (T-0128 step 7). Run from the repo root."""
import nbformat as nbf

HDR = '''import os, sys, json, hashlib, collections
sys.path.insert(0, os.path.abspath(os.path.join(os.getcwd(), '..', 'pipeline')))
os.environ.setdefault('TF_CPP_MIN_LOG_LEVEL', '3')
RUN = '20260929T230858Z-db2461b'
PHASE3 = os.path.expanduser('~/thesis-data/phase3')
RUN_DIR = os.path.join(PHASE3, RUN)
def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()'''


LAYOUT_CHECK = '''from matplotlib.text import Text
from matplotlib.backends.backend_agg import FigureCanvasAgg
problems = []
for name, fg in FIGS.items():
    FigureCanvasAgg(fg)      # the inline backend detaches the canvas once a figure is shown; re-attach to measure
    fg.canvas.draw(); rr = fg.canvas.get_renderer(); fb = fg.bbox
    for ax in fg.axes:
        lg = ax.get_legend()
        if lg is not None:
            lb = lg.get_window_extent(rr)
            for ln in ax.get_lines()[1:]:          # [0] is the chance diagonal
                pts = ax.transData.transform(np.c_[ln.get_xdata(), ln.get_ydata()])
                # resample every segment densely: a line CROSSING the box is caught, not only its vertices
                hit = any(lb.contains(x0 + t * (x1 - x0), y0 + t * (y1 - y0))
                          for (x0, y0), (x1, y1) in zip(pts, pts[1:]) for t in np.linspace(0, 1, 60))
                if hit:
                    problems.append((name, 'legend over curve', ax.get_title(), ln.get_label()[:20]))
    texts = [t for t in fg.findobj(Text) if t.get_visible() and t.get_text().strip()]
    boxes = [(t.get_text()[:30], t.get_window_extent(rr)) for t in texts]
    for i in range(len(boxes)):
        bi = boxes[i][1]
        if bi.x0 < fb.x0 - 1 or bi.y0 < fb.y0 - 1 or bi.x1 > fb.x1 + 1 or bi.y1 > fb.y1 + 40:
            problems.append((name, 'outside figure', boxes[i][0]))
        for j in range(i + 1, len(boxes)):
            bj = boxes[j][1]
            ov = max(0, min(bi.x1, bj.x1) - max(bi.x0, bj.x0)) * max(0, min(bi.y1, bj.y1) - max(bi.y0, bj.y0))
            if ov > 4 and boxes[i][0] != boxes[j][0]:
                problems.append((name, 'text overlap', boxes[i][0], boxes[j][0]))
print('layout problems: %d' % len(problems))
for p in sorted(set(problems))[:20]:
    print('  ', p)
assert not problems'''


def nb1():
    n = nbf.v4.new_notebook()
    c = [nbf.v4.new_markdown_cell('''# 01 — Feature extraction (Phase 3)

Rebuilds the Phase 3 dataset from the **frozen exports** exactly as `evaluate.py` does, and **asserts it reproduces the dataset hash recorded in the `DEC-063` run** (`ebe5d4be…`). Nothing here fits a model.

Decisions it rests on: `DEC-056` (folds, frozen exports), `DEC-057` (partial windows), `DEC-058`/`DEC-059` (metadata family, non-specific), `DEC-060` (label-free baseline, Class A attribution), `DEC-061` (session feature), `DEC-062` (16/32-bit `f_cnt`).'''),
         nbf.v4.new_code_cell(HDR + '''
import evaluate, frozen, windows, roster
base, ep, fleet, info = evaluate.assemble(frozen.FrozenQuery())
ds = evaluate.dataset_sha(base, ep, fleet)
recorded = json.load(open(os.path.join(RUN_DIR, 'results.json')))['provenance']['dataset_sha256']
print('baseline %d, episode %d, held-out fleet %d windows' % (len(base), len(ep), len(fleet)))
print('dataset sha256 %s' % ds)
assert ds == recorded, 'dataset does NOT reproduce the DEC-063 run'
print('REPRODUCES the DEC-063 run dataset exactly')'''),
         nbf.v4.new_markdown_cell('## Feature families (`DEC-058`, `DEC-061`)'),
         nbf.v4.new_code_cell('''for fam, feats in windows.FAMILIES.items():
    print('%-9s %2d  %s' % (fam, len(feats), ', '.join(feats)))
print()
print('DR_ABLATION        ', windows.DR_ABLATION)
print('DR_COUPLED_INDIRECT', windows.DR_COUPLED_INDIRECT)'''),
         nbf.v4.new_markdown_cell('## Strata by source'),
         nbf.v4.new_code_cell('''import pandas as pd
NAME = dict((v, k) for k, v in vars(roster).items() if k.isupper())
rows = [(r['_src'], NAME.get(r['dev_eui'], '?'), r['stratum']) for r in base + ep + fleet]
df = pd.DataFrame(rows, columns=['source', 'device', 'stratum'])
pd.crosstab([df.source, df.device], df.stratum, margins=True)'''),
         nbf.v4.new_markdown_cell('''## The discriminants, by stratum — Run 005, attack node

Descriptive only: this is the separation the models are asked to find. `dl_bare_at_adrackreq` is the sustained-regime discriminant (`DEC-027`); `datarate_ack_min` the session-anchored one; `actual_dr` the confound `DR_ABLATION` removes.'''),
         nbf.v4.new_code_cell('''cols = ['datarate_ack_min', 'linkadr_exchange_count', 'dl_present', 'dl_bare_at_adrackreq', 'actual_dr', 'meta_sf_mode']
e = pd.DataFrame([dict((c, r.get(c)) for c in cols + ['stratum']) for r in ep])
e.groupby('stratum')[cols].agg(lambda s: dict(collections.Counter(s)))'''),
         nbf.v4.new_markdown_cell('## Fold table (`DEC-056`, pre-registered at `08aff20`)'),
         nbf.v4.new_code_cell('''import folds
t = folds.load(check=True)
f = pd.DataFrame(t['pairs'])
print('seed', t['seed'], ' strict57 removes', t['strict57_removed'])
f.groupby('fold').agg(pairs=('pair', 'count'), attack_first=('order', lambda s: (s == 'attack_first').sum()),
                      strict57=('strict57', 'sum'))''')]
    n['cells'] = c
    n['metadata']['kernelspec'] = {'name': 'python3', 'display_name': 'Python 3', 'language': 'python'}
    return n


def nb2():
    n = nbf.v4.new_notebook()
    c = [nbf.v4.new_markdown_cell('''# 02 — Evaluation and figures (Phase 3)

Reads the **`DEC-063` run** — it does not produce the results, `evaluate.py --run` did. This notebook:

1. verifies the run's hashes and its pre-registration hash;
2. applies the `DEC-065` validity marks (withdrawn One-Class SVM operating points, †);
3. **refits the fold-0 joint/none models and asserts they reproduce the stored scores** — the determinism check;
4. draws the thesis figures: ROC curves, confusion matrices, and an AUC overview.

No setting here was chosen after the outcome; the figures plot what the run recorded.'''),
         nbf.v4.new_code_cell(HDR + '''
import numpy as np, pandas as pd, gzip, csv
ok = all(sha(os.path.join(RUN_DIR, fn)) == h for h, fn in (l.split() for l in open(os.path.join(RUN_DIR, 'SHA256SUMS'))))
res = json.load(open(os.path.join(RUN_DIR, 'results.json')))
prov = res['provenance']
val = json.load(open(os.path.join(PHASE3, RUN + '.validity-dec065.json')))
print('run hashes verify:', ok)
print('commit %s  dirty %s  prereg %s (%s)' % (prov['commit'][:7], prov['dirty'], prov['prereg_sha256'][:12], prov['prereg_ratified']))
print('validity sidecar sha256', sha(os.path.join(PHASE3, RUN + '.validity-dec065.json'))[:16], '-', len(val['invalid_cells']), 'invalid cells')
assert ok and prov['prereg_sha256'].startswith('b1b524329ec4') and not prov['dirty']
scores = pd.read_csv(os.path.join(RUN_DIR, 'window_scores.csv.gz'))
scores['flag'] = scores['flag'].astype(str) == 'True'
print('%d stored window scores' % len(scores))'''),
         nbf.v4.new_markdown_cell('## Headline table, CV, admitted 60 — † = operating point withdrawn (`DEC-065`)'),
         nbf.v4.new_code_cell('''INVALID = set(val['invalid_cells'])
def cell_key(r): return '%s|%s|%s|%s|%s' % (r['condition'], r['family'], r['ablation'], r['model'], r['scheme'])
rows = []
for r in res['results']:
    if 'headlines' not in r or r['scheme'] != 'cv' or r['condition'] != 'admitted60':
        continue
    bad = cell_key(r) in INVALID
    row = {'family': r['family'], 'ablation': r['ablation'], 'model': r['model']}
    for h in ('session', 'sustained', 'quiescent'):
        m = r['headlines'][h]
        row[h + ' F1'] = '†' if bad else round(m['f1'], 2)
        row[h + ' FPR'] = '†' if bad else round(m['fpr'], 2)
        row[h + ' AUC'] = round(m['roc_auc'], 2)
    rows.append(row)
pd.DataFrame(rows).set_index(['family', 'ablation', 'model'])'''),
         nbf.v4.new_markdown_cell('## Determinism check — refit fold 0, joint / none, compare to the stored scores'),
         nbf.v4.new_code_cell('''import evaluate, frozen
base, ep, fleet, info = evaluate.assemble(frozen.FrozenQuery())
train, test = evaluate.split(base, ep, 0, False)
Xtr, cols = evaluate.encode(train, 'joint', 'none')
Xte, _ = evaluate.encode(test, 'joint', 'none')
st = scores[(scores.family == 'joint') & (scores.ablation == 'none') & (scores.condition == 'admitted60') & (scores.fold == 0)]
for name in ('iforest', 'ocsvm', 'autoencoder'):
    s, f = evaluate.score(evaluate.fit_model(name, Xtr), Xte)
    ref = st[st.model == name]
    got = pd.DataFrame({'pair': [r['_pair'] for r in test], 'stratum': [r['stratum'] for r in test], 'score': s, 'flag': f})
    m = ref.merge(got, on=['pair', 'stratum'], suffixes=('_stored', '_refit'))
    d = float(np.max(np.abs(m.score_stored - m.score_refit)))
    print('%-11s windows %d  max |score diff| %.3g  flags identical %s' % (name, len(m), d, bool((m.flag_stored == m.flag_refit).all())))
    assert len(m) == len(test) and d < 1e-6 and (m.flag_stored == m.flag_refit).all()'''),
         nbf.v4.new_markdown_cell('## Figures'),
         nbf.v4.new_code_cell('''import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap
from sklearn.metrics import roc_curve
# Reference palette (dataviz skill), light / print. First three categorical slots validate all-pairs
# (worst CVD dE 9.2, normal-vision dE 24.0); aqua is < 3:1 on the surface, so every series is legend-named.
SURF, INK, INK2, GRID = '#fcfcfb', '#0b0b0b', '#52514e', '#e4e3df'
SERIES = {'iforest': '#2a78d6', 'ocsvm': '#eb6834', 'autoencoder': '#1baf7a'}
LABEL = {'iforest': 'Isolation Forest', 'ocsvm': 'One-Class SVM', 'autoencoder': 'Autoencoder'}
HEADS = [('session', 'attack-active', 'benign-converging', 'Session-anchored'),
         ('sustained', 'attack-keepalive', 'benign-keepalive', 'Sustained regime'),
         ('quiescent', 'attack-quiescent', 'benign-silent', 'Quiescent stratum')]
plt.rcParams.update({'figure.facecolor': SURF, 'axes.facecolor': SURF, 'savefig.facecolor': SURF,
    'axes.edgecolor': GRID, 'axes.labelcolor': INK2, 'xtick.color': INK2, 'ytick.color': INK2,
    'text.color': INK, 'axes.grid': True, 'grid.color': GRID, 'grid.linewidth': 1, 'grid.linestyle': '-',
    'font.size': 9, 'axes.titlesize': 10, 'axes.titleweight': 'bold', 'axes.spines.top': False,
    'axes.spines.right': False, 'lines.solid_capstyle': 'round', 'lines.solid_joinstyle': 'round',
    'legend.frameon': False, 'pdf.fonttype': 42})
FIG = os.path.join(PHASE3, RUN + '.figures')
os.makedirs(FIG, exist_ok=True)
def save(fig, stem):
    for ext in ('pdf', 'png'):
        fig.savefig(os.path.join(FIG, stem + '.' + ext), dpi=200, bbox_inches='tight')
cv = scores[(scores.scheme == 'cv') & (scores.condition == 'admitted60')]'''),
         nbf.v4.new_markdown_cell('### Figure 1 — ROC curves, joint / none, out-of-fold, 60 pairs'),
         nbf.v4.new_code_cell('''fig, axes = plt.subplots(1, 3, figsize=(10.5, 3.6), sharey=True)
for ax, (h, ps, ns, title) in zip(axes, HEADS):
    sub = cv[(cv.family == 'joint') & (cv.ablation == 'none')]
    ax.plot([0, 1], [0, 1], color=GRID, lw=1, zorder=1)
    for name in ('iforest', 'ocsvm', 'autoencoder'):
        m = sub[sub.model == name]
        y = np.r_[np.ones((m.stratum == ps).sum()), np.zeros((m.stratum == ns).sum())]
        s = np.r_[m[m.stratum == ps].score.values, m[m.stratum == ns].score.values]
        fpr, tpr, _ = roc_curve(y, s)
        auc = [r for r in res['results'] if r.get('scheme') == 'cv' and r.get('condition') == 'admitted60'
               and r['family'] == 'joint' and r['ablation'] == 'none' and r['model'] == name][0]['headlines'][h]['roc_auc']
        ax.plot(fpr, tpr, color=SERIES[name], lw=2, label='%s  AUC %.2f' % (LABEL[name], auc), zorder=3)
    ax.set_title(title, loc='left', color=INK)
    ax.set_xlabel('False-positive rate'); ax.set_xlim(-0.02, 1.02); ax.set_ylim(-0.02, 1.02)
    ax.set_xticks([0, 0.25, 0.5, 0.75, 1]); ax.set_yticks([0, 0.25, 0.5, 0.75, 1])   # no ticks outside 0..1
    ax.legend(loc='center', fontsize=8, handlelength=1.4)   # curves hug the edges; the middle is empty
axes[0].set_ylabel('True-positive rate')
fig.suptitle('ROC, joint features, no ablation — Isolation Forest sits below the diagonal: it ranks the honest arm as more anomalous',
             x=0.01, ha='left', fontsize=9, color=INK2, y=1.02)
fig.tight_layout(); save(fig, 'fig1_roc_joint_none'); FIGS = {'fig1': fig}; plt.show()'''),
         nbf.v4.new_markdown_cell('### Figure 2 — Confusion matrices at the pre-registered operating point, joint / none'),
         nbf.v4.new_code_cell('''BLUE = LinearSegmentedColormap.from_list('seqblue', ['#f0efec', '#b7d3f6', '#6da7ec', '#2a78d6', '#184f95'])
fig, axes = plt.subplots(3, 3, figsize=(8.4, 8.2))
for i, (h, ps, ns, title) in enumerate(HEADS):
    for j, name in enumerate(('iforest', 'ocsvm', 'autoencoder')):
        r = [r for r in res['results'] if r.get('scheme') == 'cv' and r.get('condition') == 'admitted60'
             and r['family'] == 'joint' and r['ablation'] == 'none' and r['model'] == name][0]['headlines'][h]
        M = np.array([[r['tp'], r['fn']], [r['fp'], r['tn']]])
        ax = axes[i, j]; ax.grid(False)
        ax.imshow(M, cmap=BLUE, vmin=0, vmax=60)
        for (a, b), v in np.ndenumerate(M):
            ax.text(b, a, str(v), ha='center', va='center', fontsize=12, fontweight='bold',
                    color='#ffffff' if v >= 36 else INK)
        ax.set_xticks([0, 1], ['flagged', 'not flagged']); ax.set_yticks([0, 1], ['attack', 'benign'])
        ax.tick_params(length=0)
        for s in ax.spines.values(): s.set_visible(False)
        if i == 0: ax.set_title(LABEL[name], color=INK)
        if j == 0: ax.set_ylabel(title, color=INK, fontweight='bold')
        ax.set_xlabel('F1 %.2f · FPR %.2f' % (r['f1'], r['fpr']), color=INK2, fontsize=8)
fig.suptitle('Counts of the 60 paired windows per stratum, out-of-fold', x=0.01, ha='left', fontsize=9, color=INK2)
fig.tight_layout(); save(fig, 'fig2_confusion_joint_none'); FIGS['fig2'] = fig; plt.show()'''),
         nbf.v4.new_markdown_cell('''### Figure 3 — ROC-AUC across every feature set and model

Diverging around **chance (0.5)**: blue = ranks the attack as more anomalous, red = ranks the *honest* arm as more anomalous (inversion). AUC is retained for every cell, including those whose operating points `DEC-065` withdrew.'''),
         nbf.v4.new_code_cell('''DIV = LinearSegmentedColormap.from_list('div', ['#a52a2a', '#e34948', '#f3b3b2', '#f0efec', '#b7d3f6', '#2a78d6', '#104281'])
SETS = [('metadata', 'none'), ('metadata', 'dr'), ('metadata', 'dr+indirect'), ('control', 'none'), ('control', 'dr'),
        ('joint', 'none'), ('joint', 'dr'), ('joint', 'dr+indirect')]
MODELS = ('iforest', 'ocsvm', 'autoencoder')
fig, axes = plt.subplots(1, 3, figsize=(10.5, 4.6), sharey=True)
for ax, (h, ps, ns, title) in zip(axes, HEADS):
    A = np.array([[[r for r in res['results'] if r.get('scheme') == 'cv' and r.get('condition') == 'admitted60'
                    and r['family'] == f and r['ablation'] == a and r['model'] == m][0]['headlines'][h]['roc_auc']
                   for m in MODELS] for f, a in SETS])
    ax.grid(False); ax.imshow(A, cmap=DIV, vmin=0, vmax=1, aspect='auto')
    for (a, b), v in np.ndenumerate(A):
        ax.text(b, a, '%.2f' % v, ha='center', va='center', fontsize=8.5,
                color='#ffffff' if (v <= 0.15 or v >= 0.85) else INK)
    ax.set_xticks(range(3), [LABEL[m].replace(' ', '\\n', 1) for m in MODELS], fontsize=8)
    ax.set_yticks(range(len(SETS)), ['%s / %s' % s for s in SETS])
    ax.tick_params(length=0)
    for s in ax.spines.values(): s.set_visible(False)
    ax.set_title(title, loc='left', color=INK)
fig.suptitle('ROC-AUC, out-of-fold, 60 pairs — 0.5 is chance; below 0.5 the detector ranks the honest arm as the anomaly',
             x=0.01, ha='left', fontsize=9, color=INK2, y=1.02)
fig.tight_layout(); save(fig, 'fig3_auc_overview'); FIGS['fig3'] = fig; plt.show()'''),
         nbf.v4.new_markdown_cell('### Layout check — no legend over a curve, no overlapping labels, nothing clipped'),
         nbf.v4.new_code_cell(LAYOUT_CHECK),
         nbf.v4.new_code_cell('''names = sorted(os.listdir(FIG))
with open(os.path.join(FIG, 'SHA256SUMS'), 'w') as fh:
    for n in names:
        if n != 'SHA256SUMS':
            fh.write('%s  %s\\n' % (sha(os.path.join(FIG, n)), n))
print(open(os.path.join(FIG, 'SHA256SUMS')).read())''')]
    n['cells'] = c
    n['metadata']['kernelspec'] = {'name': 'python3', 'display_name': 'Python 3', 'language': 'python'}
    return n


if __name__ == '__main__':
    import os
    os.makedirs('notebooks', exist_ok=True)
    nbf.write(nb1(), 'notebooks/01_feature_extraction.ipynb')
    nbf.write(nb2(), 'notebooks/02_evaluation_and_figures.ipynb')
    print('written')
