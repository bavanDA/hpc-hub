// Demo data for the Files page: a made-up home folder on every cluster, and two copies in the list.
import { pictureAt } from './pictures'
import type { CopyPlan, Entry, FileData, Listing, Place, Transfer } from '../types/files'

const now = Math.floor(Date.now() / 1000)
const HOUR = 3600, DAY = 24 * HOUR
const HOME = '/home/jdoe'
const THESIS = '/mmfs1/project/mygroup/jdoe/heatwave'

const d = (name: string, age: number): Entry => ({ name, kind: 'd', size: 4096, mtime: now - age })
const f = (name: string, size: number, age: number): Entry => ({ name, kind: 'f', size, mtime: now - age })

const TREE: Record<string, Entry[]> = {
  [HOME]: [
    d('data', 3 * DAY), d('envs', 40 * DAY), d('notebooks', 2 * HOUR), d('projects', 5 * HOUR),
    d('slurm-logs', 20 * 60), d('paper-reading', HOUR), d('.cache', 9 * DAY), f('.bashrc', 1_204, 120 * DAY), f('README.md', 2_310, 6 * DAY),
    f('train.py', 8_942, 35 * 60), f('run_job.sbatch', 612, 50 * 60), f('loss_curve.png', 184_220, 3 * HOUR),
    f('paper_draft.pdf', 2_481_903, 2 * DAY), f('results.tar.gz', 1_532_884_112, 4 * DAY),
    f('slurm-123456.out', 48_311, 12 * 60), f('environment.yml', 734, 40 * DAY), f('metrics.csv', 96_120, 3 * HOUR),
  ],
  [`${HOME}/projects`]: [
    d('climate-model', 5 * HOUR), d('protein-fold', 12 * DAY), d('heatwave', 400 * DAY), f('notes.txt', 3_120, DAY),
  ],
  [`${HOME}/projects/climate-model`]: [
    d('src', 5 * HOUR), d('data', 2 * DAY), d('results', 6 * HOUR), d('checkpoints', 6 * HOUR),
    f('train.py', 1_204, 30 * 60), f('run.slurm', 702, 5 * HOUR), f('README.md', 1_845, 9 * DAY),
    f('config.yaml', 1_310, 5 * HOUR),
  ],
  [`${HOME}/proj`]: [d('notes', 20 * 60)],
  [`${HOME}/proj/notes`]: [f('report.html', 1_204, 20 * 60), f('plan.md', 410, DAY)],
  [`${HOME}/notebooks`]: [f('explore.ipynb', 412_004, 2 * HOUR), f('plots.ipynb', 1_204_331, 3 * DAY)],
  [`${HOME}/slurm-logs`]: Array.from({ length: 8 }, (_, i) =>
    f(`slurm-12345${i}.out`, 2_000 + i * 731, (i + 1) * 3 * HOUR)),
  [`${HOME}/data`]: [d('raw', 30 * DAY), d('processed', 3 * DAY), f('stations.csv', 5_812_331, 30 * DAY)],
  [`${HOME}/envs`]: [d('torch', 40 * DAY), d('jax', 60 * DAY)],
  [`${HOME}/.cache`]: [],
  [THESIS]: [
    d('src', 2 * HOUR), d('data', 6 * DAY), d('figures', HOUR), d('results', 40 * 60), d('slurm-logs', 25 * 60),
    f('README.md', 1_845, 9 * DAY), f('train.py', 1_204, 30 * 60), f('run.slurm', 702, 5 * HOUR),
    f('config.yaml', 1_310, 5 * HOUR), f('environment.yml', 734, 40 * DAY),
  ],
  [`${THESIS}/figures`]: [f('scores.csv', 213, 2 * HOUR), f('fig2_skill.png', 32_898, HOUR), f('fig2_skill.py', 2_310, HOUR)],
  [`${HOME}/paper-reading`]: [f('graphcast.pdf', 9_812_404, DAY), f('graphcast.txt', 214_300, DAY), f('notes.md', 2_204, HOUR)],
  [`${THESIS}/src`]: [f('model.py', 6_120, 2 * HOUR), f('data.py', 3_410, DAY), f('metrics.py', 1_980, 3 * DAY)],
  [`${THESIS}/data`]: [d('raw', 30 * DAY), d('processed', 6 * DAY)],
  [`${THESIS}/results`]: [f('metrics.csv', 96_120, 40 * 60), f('loss_curve.png', 184_220, 40 * 60)],
  [`${THESIS}/slurm-logs`]: [f('slurm-123456.out', 48_311, 12 * 60), f('slurm-123455.out', 12_904, 3 * HOUR)],
  [`${HOME}/paper`]: [d('figures', 2 * DAY), f('main.tex', 18_204, 3 * HOUR), f('refs.bib', 9_310, 4 * DAY)],
  '/project/mygroup/jdoe': [d('shared-data', 20 * DAY), d('models', 8 * DAY), f('ACCESS.md', 420, 200 * DAY)],
  '/scratch/jdoe': [d('tmp-run-0412', 6 * HOUR), f('big_output.h5', 48_210_993_112, 6 * HOUR)],
}

const TEXTS: Record<string, string> = {
  'report.html': `<!doctype html>
<html><head><title>Run report</title>
<style>body{font:15px system-ui,sans-serif;margin:32px;color:#222}td,th{padding:4px 12px;border-bottom:1px solid #ddd}
h1{color:#1c5fb0}</style></head>
<body><h1>Climate model: run report</h1>
<p>Seeds 1 to 3 on Wulver, 40 runs each.</p>
<table><tr><th>Seed</th><th>Val loss</th><th>Time</th></tr>
<tr><td>1</td><td>0.152</td><td>41 min</td></tr><tr><td>2</td><td>0.149</td><td>43 min</td></tr>
<tr><td>3</td><td>0.155</td><td>40 min</td></tr></table>
<p id="js">This line stays as it is: scripts don't run.</p>
<script>document.getElementById('js').textContent = 'A script ran.'</script>
</body></html>
`,
  'plan.md': `# Plan

- Run seeds 4 and 5
- Compare with **seed 2**
`,
  'README.md': `# Climate model runs

Runs for the regional climate model on Wulver, by **jdoe**. The data are 48,213 station days from the
2026 wave. For job options, see the [sbatch manual](https://slurm.schedmd.com/sbatch.html).

> **Note:** \`results/\` holds seeds 1 to 3. Seeds 4 and 5 run next.

## Status

| Seed | Runs | Val loss | Time   |
|-----:|-----:|---------:|:-------|
|    1 |   40 |    0.152 | 41 min |
|    2 |   40 |    0.149 | 40 min |
|    3 |   40 |    0.151 | 42 min |

## To do

- [x] Clean the raw files with \`data/clean.py\`
- [x] Fit the downscaling model
- [ ] Run seeds 4 and 5
- [ ] Write up chapter 3

## Method

Each station $i$ has a weight $w_i$ from its region. The weighted loss is

$$
L_w = \\frac{\\sum_{i=1}^{n} w_i \\, (y_i - \\hat{y}_i)^2}{\\sum_{i=1}^{n} w_i}
$$

The loss settles after about 25 epochs:

![Loss per epoch](loss_curve.png)

## Run it

\`\`\`bash
module load cuda
sbatch run_job.sbatch --epochs 40   # about 45 min
\`\`\`

\`\`\`python
import torch

def weighted_loss(y, y_hat, w):
    """Mean squared error with weights w."""
    return torch.sum(w * (y - y_hat) ** 2) / torch.sum(w)
\`\`\`
`,
  'train.py': `"""Train the downscaling model on one GPU."""

import argparse
from pathlib import Path

import torch
from torch.utils.data import DataLoader

from model import Downscaler
from data import StationDataset


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--epochs", type=int, default=40)
    p.add_argument("--batch", type=int, default=64)
    p.add_argument("--out", type=Path, default=Path("results"))
    args = p.parse_args()

    device = "cuda" if torch.cuda.is_available() else "cpu"
    data = DataLoader(StationDataset("data/processed"), batch_size=args.batch, shuffle=True)
    model = Downscaler().to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=3e-4)

    for epoch in range(args.epochs):
        for x, y in data:
            loss = model.loss(x.to(device), y.to(device))
            opt.zero_grad()
            loss.backward()
            opt.step()
        print(f"epoch {epoch} loss {loss.item():.4f}")

    args.out.mkdir(exist_ok=True)
    torch.save(model.state_dict(), args.out / "model.pt")


if __name__ == "__main__":
    main()
`,
  'run_job.sbatch': `#!/bin/bash
#SBATCH --job-name=downscale
#SBATCH --partition=gpu
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=8
#SBATCH --mem=32G
#SBATCH --time=12:00:00
#SBATCH --account=mygroup

module load cuda
source ~/envs/torch/bin/activate
python train.py --epochs 40
`,
  'slurm-123456.out': Array.from({ length: 40 }, (_, i) =>
    `epoch ${i} loss ${(1.8 * Math.exp(-i / 9) + 0.12).toFixed(4)}`).join('\n') + '\n',
  'metrics.csv': 'epoch,loss,val_loss\n' + Array.from({ length: 30 }, (_, i) =>
    `${i},${(1.8 * Math.exp(-i / 9) + 0.12).toFixed(4)},${(1.9 * Math.exp(-i / 10) + 0.15).toFixed(4)}`).join('\n'),
  'environment.yml': 'name: torch\nchannels:\n  - conda-forge\ndependencies:\n  - python=3.12\n  - pytorch\n'
    + '  - xarray\n',
  '.bashrc': '# .bashrc\nexport PATH="$HOME/.local/bin:$PATH"\nalias sq="squeue -u $USER"\n',
}

function chart(): string {
  const pts = Array.from({ length: 40 }, (_, i) => `${20 + i * 9},${200 - 160 * Math.exp(-i / 9)}`).join(' ')
  const val = Array.from({ length: 40 }, (_, i) => `${20 + i * 9},${195 - 150 * Math.exp(-i / 10)}`).join(' ')
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="400" height="240" viewBox="0 0 400 240">
<rect width="400" height="240" fill="#ffffff"/>
<g stroke="#e6e6e9">${[60, 100, 140, 180].map((y) => `<line x1="20" x2="380" y1="${y}" y2="${y}"/>`).join('')}</g>
<polyline points="${pts}" fill="none" stroke="#3584e4" stroke-width="3"/>
<polyline points="${val}" fill="none" stroke="#e66100" stroke-width="3" stroke-dasharray="6 4"/>
<text x="20" y="28" font-family="sans-serif" font-size="15" font-weight="bold" fill="#333">Loss per epoch</text>
<text x="300" y="28" font-family="sans-serif" font-size="12" fill="#3584e4">train</text>
<text x="340" y="28" font-family="sans-serif" font-size="12" fill="#e66100">val</text>
</svg>`
  return btoa(svg)
}

function list({ path = '' }: { path?: string }): Listing {
  const p = !path || path === '~' ? HOME : path.replace(/^~/, HOME).replace(/(.)\/+$/, '$1')
  const entries = TREE[p]
  if (!entries) throw new Error(`find: '${p}': No such file or directory`)
  return { path: p, entries }
}

function read({ path }: { path: string }): FileData {
  const name = path.split('/').pop() ?? ''
  const picture = pictureAt(path)
  if (picture) return { kind: 'image', mime: 'image/webp', size: picture.length, data: picture, cut: false }
  if (/\.(png|jpe?g|gif|svg|webp)$/i.test(name)) {
    return { kind: 'image', mime: 'image/svg+xml', size: 1, data: chart(), cut: false }
  }
  const text = TEXTS[name] ?? `${name}\n\nMade-up content for the demo.\n`
  return { kind: 'text', mime: 'text/plain', size: text.length, text, cut: false }
}

const places: Place[] = [
  { label: 'Home', path: HOME }, { label: 'Project', path: '/project/mygroup/jdoe' },
  { label: 'Scratch', path: '/scratch/jdoe' },
]

const plan: CopyPlan = {
  sizes: [{ name: 'checkpoints', size: 18_402_331_904 }, { name: 'data', size: 2_204_113_920 },
    { name: 'results', size: 412_330_112 }, { name: 'src', size: 1_204_331 }, { name: 'config.yaml', size: 1_310 },
    { name: 'README.md', size: 1_845 }, { name: 'run.slurm', size: 702 }],
  total: 21_020_985_124,
}

const transfers: Transfer[] = [
  { id: 'demo1', title: 'climate-model: Wulver → Yale:/home/jdoe/projects', how: 'laptop',
    done: 1_804_331_008, total: 4_210_993_112, status: '', finished: false, error: '' },
  { id: 'demo2', title: 'results: Wulver → SDSC:/expanse/lustre/projects/abc123/jdoe · Globus',
    how: 'globus', done: 1204, total: 1204, status: 'Done · 12.4 GB · 1204 files', finished: true, error: '' },
]

export const answers: Record<string, unknown> = {
  'files.list': list, 'files.places': places, 'files.read': read, 'files.copy_plan': plan,
  'files.real_path': ({ path }: { path: string }) => path.replace(/^~(?=\/|$)/, HOME),
  'files.transfers': transfers, 'files.copy': { id: 'demo3' }, 'files.mkdir': null,
  'files.rename': null, 'files.delete': null, 'files.move': [], 'files.copied_here': [], 'files.open_here': null, 'files.open_page': null,
  'files.show_here': null,
  'files.here_folder': '/home/jdoe/Downloads/HPC Hub/wulver', 'files.zip': 'results.zip',
  'files.zip_many': 'files.zip', 'files.extract': null, 'files.taken': [], 'files.taken_inside': { names: [], count: 0 },
  'files.cancel_transfer': null,
}
