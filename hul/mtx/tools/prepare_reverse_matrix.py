#!/usr/bin/env python3
"""Prepare the reverse-field SC x MRPC acceptance masks and the 2D matrix tables, and check them.

Inputs: --histograms, a directory written by export_matrix_histograms.C (histogram-bins.csv, histogram-summary.csv) and by
matrix_acceptance_overlay.C (sc_mrpc_acceptance_{narrow,1bin}[_alltracks].csv); --routing, the pairs CSV of the v2 routing
(one row per SC cluster x MRPC cluster with the HUL bank and channel labels). The narrow mask is the occupied bins of the
selected all-charge histogram, the 1-bin mask that mask grown by one bin (including the diagonal neighbours).
Writes the pairs, the logical bindings and the allowed labels to --output, runs the table generator (default: make_mtx_tables.py
next to this file) into --output/param, decodes every element of the two 2D tables again, and writes validation-summary.json
with the git blob of the generator that was used. No board access.
"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys

SC_LABELS = list(range(1, 16)) + [0] + list(range(17, 23))
GRID = {(x, y) for x in range(22) for y in range(12)}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def rows(path):
    with path.open(newline='') as stream:
        return list(csv.DictReader(stream))


def write_csv(path, data):
    with path.open('x', newline='') as stream:
        writer = csv.DictWriter(stream, list(data[0]), lineterminator='\n')
        writer.writeheader()
        writer.writerows(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--histograms', required=True, type=Path)
    parser.add_argument('--routing', required=True, type=Path)
    parser.add_argument('--generator', type=Path, default=Path(__file__).resolve().with_name('make_mtx_tables.py'))
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    raw = args.generator.read_bytes()
    generator_blob = hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()
    histograms = {}
    for row in rows(args.histograms/'histogram-bins.csv'):
        key = row['histogram']
        point = int(row['sc_cluster']), int(row['mrpc_cluster'])
        values = histograms.setdefault(key, {})
        require(point not in values, 'Duplicate histogram bin')
        value = float(row['count'])
        require(value >= 0 and value < float('inf'), 'Invalid histogram count')
        values[point] = value
    require(len(histograms) == 6 and all(set(h) == GRID for h in histograms.values()),
            'Expected six complete histograms')
    summaries = rows(args.histograms/'histogram-summary.csv')
    require({r['histogram'] for r in summaries} == set(histograms) and len(summaries) == 6,
            'Unexpected histogram summaries')
    by_name = {r['histogram']: r for r in summaries}
    for suffix in ('', 'a2'):
        total = histograms[f'hixy{suffix}_sc_rpc_p117']
        positive = histograms[f'hixyp{suffix}_sc_rpc_p117']
        negative = histograms[f'hixym{suffix}_sc_rpc_p117']
        require(all(total[p] == positive[p]+negative[p] for p in GRID),
                'All-charge histogram differs from charge sum')
        for column in ('regular_sum', 'flow_sum', 'entries'):
            require(float(by_name[f'hixy{suffix}_sc_rpc_p117'][column]) ==
                    float(by_name[f'hixyp{suffix}_sc_rpc_p117'][column])+
                    float(by_name[f'hixym{suffix}_sc_rpc_p117'][column]),
                    'Charge summary differs: '+column)
    reference = histograms['hixya2_sc_rpc_p117']
    narrow = {p for p in GRID if reference[p] > 0}
    wide = {p for p in GRID if any(max(abs(p[0]-s[0]), abs(p[1]-s[1])) <= 1 for s in narrow)}
    # Check the independently generated ROOT masks and both display variants.
    for mode, expected in (('narrow', narrow), ('1bin', wide)):
        for suffix in ('', '_alltracks'):
            mask = rows(args.histograms/f'sc_mrpc_acceptance_{mode}{suffix}.csv')
            require(len(mask) == 264 and {(int(r['sc_cluster']), int(r['mrpc_cluster'])) for r in mask} == GRID,
                    'Mask grid incomplete')
            for r in mask:
                p = int(r['sc_cluster']), int(r['mrpc_cluster'])
                require(int(r['accept']) == int(p in expected) and int(r['occupied']) == int(p in narrow)
                        and float(r['reference_count']) == reference[p], 'ROOT/Python mask disagreement')
    template = rows(args.routing)
    require(len(template) == 264 and {(int(r['sc_cluster']), int(r['mrpc_cluster'])) for r in template} == GRID,
            'Incomplete routing grid')
    pairs = []
    for row in template:
        x, y = int(row['sc_cluster']), int(row['mrpc_cluster'])
        require(row['sc_hul_bank'] == 'mezzanine_u' and row['mrpc_hul_bank'] == 'main_u'
                and int(row['sc_hul_channel_label']) == SC_LABELS[x]
                and int(row['mrpc_hul_channel_label']) == y+1, 'Routing differs from the v2 routing')
        row.update(accept_narrow=int((x, y) in narrow), accept_1bin=int((x, y) in wide),
                   firmware_sc_index=SC_LABELS[x], firmware_mrpc_index=y+1,
                   status=row['status'].replace('NUMBERING_ORIGIN_UNCONFIRMED',
                         'LABEL_EQUALS_ELEMENT;HARDWARE_UNVERIFIED'))
        pairs.append(row)
    args.output.mkdir(parents=True, exist_ok=True)
    pair_path = args.output/'hul-matrix-pairs.csv'
    write_csv(pair_path, pairs)
    logical = [{'sc_cluster': x, 'mrpc_cluster': y, 'accept_narrow': int((x, y) in narrow),
                'accept_1bin': int((x, y) in wide)} for x, y in sorted(GRID)]
    write_csv(args.output/'matrix-trigger-bindings.csv', logical)
    for mode in ('narrow', '1bin'):
        write_csv(args.output/f'hul-matrix-{mode}-allowed-labels.csv', [r for r in pairs if r['accept_'+mode]])
    subprocess.run([sys.executable, str(args.generator), str(pair_path), '--out', str(args.output/'param')], check=True)
    # Decode every TOF-major/SCH-minor loader record independently, including zeros.
    for mode in ('narrow', '1bin'):
        lines = [s.split() for s in (args.output/'param'/f'matrix2d_{mode}.txt').read_text().splitlines()
                 if s.strip() and not s.lstrip().startswith('#')]
        require(len(lines) == 28*64, 'Incorrect loader record count')
        accepted = {(int(r['mrpc_hul_channel_label']), int(r['sc_hul_channel_label']))
                    for r in pairs if r['accept_'+mode]}
        for index, tokens in enumerate(lines):
            tof, sch = divmod(index, 64)
            require(tokens == [f'SCH{sch:02d}', str(int((tof, sch) in accepted))],
                    'Loader table round-trip mismatch')
    info = {'field': 'reverse', 'reference_histogram': 'hixya2_sc_rpc_p117',
            'charge_policy': 'both', 'mask_seed': 'selected all-charge regular bin content > 0',
            'margin_rule': 'one clipped 3x3 dilation, including diagonal neighbors',
            'narrow_pairs': len(narrow), 'one_bin_pairs': len(wide), 'logical_pairs': 264,
            'positive_seed_bins': sum(v > 0 for v in histograms['hixypa2_sc_rpc_p117'].values()),
            'negative_seed_bins': sum(v > 0 for v in histograms['hixyma2_sc_rpc_p117'].values()),
            'generator_git_blob': generator_blob,
            'routing_sha256': hashlib.sha256(args.routing.read_bytes()).hexdigest(),
            'checks': ['charge sum in every regular bin and summary flow/entries',
                       'ROOT/Python agreement for all 264 bins and both displays',
                       'SC labels of the v2 routing, including SC cluster 15 -> element 0',
                       'all 1792 loader elements in each 2D table, unused inputs off'],
            'hardware_validation': False, 'event_efficiency_evaluated': False}
    (args.output/'validation-summary.json').write_text(json.dumps(info, indent=2)+'\n')
    print(json.dumps(info, indent=2))


if __name__ == '__main__':
    main()
