#!/usr/bin/env python3
"""Link the HUL-MTX inputs of the wiring sheet to the SC and MRPC clusters, by signal label, never by row.

Inputs:
  --sheet2            the discriminator-to-HUL sheet of the wiring table as CSV (20 columns). Its blocks are laid out
                      independently: the detector signals on the left (signal, discriminator, coincidence label), the HUL-MTX
                      inputs (bank selector columns 7..9, channel 10, assignment 11, NIM destination 12) and the HUL-TRG
                      NIM inputs (16..19).
  --members           one row per detector signal (name, fem_ip, ch, source_line), e.g. matrix-cluster-members.csv
  --logical-bindings  one row per SC cluster x MRPC cluster (sc_cluster, mrpc_cluster, accept_narrow, accept_1bin)
Writes to --output: the HUL-MTX input of every cluster, the signals of every input, the pairs with the HUL bank and channel
labels (the input of make_mtx_tables.py), the allowed labels of each mask, the MTX-to-TRG NIM routes, the unassigned inputs,
the assignments whose coincidence text disagrees, and summary.json with the SHA-256 of the sheet. No board access.
"""
import argparse
import collections
import csv
import hashlib
import json
from pathlib import Path
import re


def read_csv(path):
    with path.open(encoding='utf-8-sig',newline='') as stream:
        return list(csv.DictReader(stream))


def write_csv(path, rows, columns=None):
    with path.open('w',encoding='utf-8',newline='') as stream:
        w=csv.DictWriter(stream,columns or list(rows[0]),lineterminator='\n')
        w.writeheader();w.writerows(rows)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--sheet2',required=True,type=Path)
    p.add_argument('--logical-bindings',required=True,type=Path)
    p.add_argument('--members',required=True,type=Path)
    p.add_argument('--output',required=True,type=Path)
    p.add_argument('--corrected-sc-labels',action='store_true',help='apply the corrected SC input labels: cluster 15 -> 0, clusters 16..21 -> 17..22')
    args=p.parse_args()
    raw=args.sheet2.read_bytes()
    sheet_sha256=hashlib.sha256(raw).hexdigest()
    rows=list(csv.reader(raw.decode('utf-8-sig').splitlines()))
    if any(len(r)!=20 for r in rows):
        raise ValueError('Unexpected sheet-2 shape')
    # The first two header rows apply only to the right-hand blocks. The left
    # detector table already has a valid RPC0-D00 signal on physical row 2.
    left={}
    for line,row in enumerate(rows[1:],2):
        if not row[1].strip():continue
        name=row[1].strip().replace(' ','-')
        if name in left:raise ValueError('Duplicate left-block signal')
        left[name]={'line':line,'cable':row[1].strip(),'coincidence':row[5].strip(),
                    'discriminator':row[2].strip(),'discri_channel':row[3].strip(),
                    'discri_or_cable':row[4].strip()}
    members={r['name']:r for r in read_csv(args.members)}
    if not members or not set(members).issubset(left):
        raise ValueError('Detector signal set differs between sheets')
    inputs=[];unused=[];nim_outputs=[];trg_inputs=[]
    for line,row in enumerate(rows[2:],3):
        row=[v.strip() for v in row]
        selectors=[i for i in (7,8,9) if row[i] in ('0','1')]
        if selectors and row[10].isdigit():
            if len(selectors)!=1:raise ValueError('Multiple HUL-MTX banks on one record')
            idx=selectors[0];channel=int(row[10]);selection=int(row[idx])
            if idx==9:
                if selection==1 and row[12]:
                    nim_outputs.append({'sheet_row':line,'mtx_nim_out_label':channel,'destination':row[12]})
                continue
            bank=('main' if idx==7 else 'mezzanine')+('_u' if selection==0 else '_d')
            assign=row[11]
            if not assign:
                unused.append({'sheet_row':line,'hul_bank':bank,'hul_channel_label':channel,'status':'NO_ASSIGNMENT_IN_SOURCE'})
                continue
            mrpc=re.fullmatch(r'RPC([0-2])-(\d\d),(\d\d)',assign)
            sc=re.fullmatch(r'SC1,2-(\d+)(?:,(\d+))?',assign)
            if mrpc:
                plate,lo,hi=map(int,mrpc.groups())
                if lo%2 or hi!=lo+1 or hi>=8:raise ValueError('Invalid MRPC pair')
                cluster=4*plate+lo//2;axis='y'
                names=[f'RPC{plate}-{side}{segment:02d}' for segment in (lo,hi) for side in ('U','D')]
            elif sc:
                lo=int(sc[1]);hi=int(sc[2]) if sc[2] is not None else lo
                if lo%2 or (hi!=lo+1 and (lo,hi)!=(42,42)):raise ValueError('Invalid SC pair')
                cluster=lo//2;axis='x'
                names=[f'SC{module}-{side}{segment}' for module in (1,2) for segment in range(lo,hi+1) for side in ('U','D')]
            else:
                raise ValueError('Unrecognized matrix assignment '+assign)
            if not set(names).issubset(members):raise ValueError('Input group has an unknown detector signal')
            coincidences=sorted({left[name]['coincidence'] for name in names})
            status='ASSIGN_LABEL_LINKED' if coincidences==[assign] else 'ASSIGN_LABEL_LINKED_WITH_COINCIDENCE_TEXT_CONFLICT'
            inputs.append({'sheet_row':line,'histogram_axis':axis,'cluster':cluster,
                           'hul_bank':bank,'hul_channel_label':channel,'assign':assign,
                           'member_names':';'.join(names),'left_coincidence_labels':';'.join(coincidences),
                           'numbering_origin':'UNCONFIRMED','firmware_index':'UNBOUND','status':status})
        # Parse the HUL-TRG block independently of the left and HUL-MTX blocks.
        if row[16]=='0' and row[17].isdigit() and row[19].startswith('HUL-MTX NIM OUT'):
            match=re.fullmatch(r'HUL-MTX NIM OUT (\d+)',row[19])
            if not match:raise ValueError('Unexpected NIM route')
            trg_inputs.append({'sheet_row':line,'trg_nim_in_label':int(row[17]),'mtx_nim_out_label':int(match[1])})
    byaxis={axis:{r['cluster']:r for r in inputs if r['histogram_axis']==axis} for axis in ('x','y')}
    if set(byaxis['x'])!=set(range(22)) or set(byaxis['y'])!=set(range(12)):
        raise ValueError('Incomplete cluster-to-HUL assignment')
    physical=[(r['hul_bank'],r['hul_channel_label']) for r in inputs]
    if len(physical)!=len(set(physical)):raise ValueError('Duplicate HUL-MTX input')
    expected_sc=list(range(1,16))+list(range(17,24))
    if [byaxis['x'][i]['hul_channel_label'] for i in range(22)]!=expected_sc:
        raise ValueError('SC source channel sequence differs; do not fill the channel-16 gap')
    if args.corrected_sc_labels:
        # The sheet labels are wrong at the end of the SC sequence: the group of slats 30,31 is channel 0, the rest follow.
        corrected={15:0,**{c:c+1 for c in range(16,22)}}
        for c,label in corrected.items():
            byaxis['x'][c]['hul_channel_label']=label
            byaxis['x'][c]['status']+=';CORRECTED_LABEL'
        expected_sc=[byaxis['x'][i]['hul_channel_label'] for i in range(22)]
    if any(byaxis['x'][i]['hul_bank']!='mezzanine_u' for i in range(22)):
        raise ValueError('Unexpected SC HUL bank')
    if [byaxis['y'][i]['hul_channel_label'] for i in range(12)]!=list(range(1,13)):
        raise ValueError('Unexpected MRPC source channel labels')
    if any(byaxis['y'][i]['hul_bank']!='main_u' for i in range(12)):
        raise ValueError('Unexpected MRPC HUL bank')
    links=[]
    for route in nim_outputs:
        match=re.fullmatch(r'HUL-TRG NIM IN (\d+)',route['destination'])
        if not match:raise ValueError('Unexpected destination')
        idx=int(match[1]);back=next((r for r in trg_inputs if r['mtx_nim_out_label']==route['mtx_nim_out_label'] and r['trg_nim_in_label']==idx),None)
        if not back:raise ValueError('NIM route does not agree between the two source blocks')
        links.append({**route,'trg_nim_in_label':idx,'trg_source_row':back['sheet_row'],'status':'SOURCE_BLOCKS_AGREE;FIRMWARE_OUTPUT_SELECTION_UNBOUND'})
    if len(links)!=4:raise ValueError('Expected four MTX-to-TRG NIM routes')
    linked_members=[]
    for entry in inputs:
        for name in entry['member_names'].split(';'):
            r=members[name];leftrow=left[name]
            linked_members.append({'histogram_axis':entry['histogram_axis'],'cluster':entry['cluster'],
                                   'hul_bank':entry['hul_bank'],'hul_channel_label':entry['hul_channel_label'],
                                   'assign':entry['assign'],'name':name,'fem_ip':r['fem_ip'],'hrtdc_ch':r['ch'],
                                   'sheet1_row':r['source_line'],'sheet2_member_row':leftrow['line'],
                                   'sheet2_hul_row':entry['sheet_row'],'source_discri_or_cable':leftrow['discri_or_cable'],
                                   'coincidence_label':leftrow['coincidence'],'status':entry['status']})
    if len(linked_members)!=len(members) or len({r['name'] for r in linked_members})!=len(members):
        raise ValueError('A detector signal is missing or assigned more than once')
    pairs=[]
    for r in read_csv(args.logical_bindings):
        x,y=int(r['sc_cluster']),int(r['mrpc_cluster']);sc=byaxis['x'][x];mrpc=byaxis['y'][y]
        pairs.append({'sc_cluster':x,'mrpc_cluster':y,'sc_hul_bank':sc['hul_bank'],
                      'sc_hul_channel_label':sc['hul_channel_label'],'mrpc_hul_bank':mrpc['hul_bank'],
                      'mrpc_hul_channel_label':mrpc['hul_channel_label'],
                      'accept_narrow':int(r['accept_narrow']),'accept_1bin':int(r['accept_1bin']),
                      'sc_source_row':sc['sheet_row'],'mrpc_source_row':mrpc['sheet_row'],
                      'firmware_sc_index':'UNBOUND','firmware_mrpc_index':'UNBOUND',
                      'status':sc['status']+';NUMBERING_ORIGIN_UNCONFIRMED'})
    if len(pairs)!=264:
        raise ValueError('Expected 22 x 12 cluster pairs')
    if len({(r['sc_hul_bank'],r['sc_hul_channel_label'],r['mrpc_hul_bank'],r['mrpc_hul_channel_label']) for r in pairs})!=264:
        raise ValueError('Pair mapping is not one-to-one')
    args.output.mkdir(parents=True,exist_ok=True)
    write_csv(args.output/'hul-matrix-inputs.csv',inputs)
    write_csv(args.output/'hul-matrix-members.csv',linked_members)
    write_csv(args.output/'hul-matrix-pairs.csv',pairs)
    write_csv(args.output/'hul-mtx-to-trg-nim.csv',links)
    write_csv(args.output/'hul-matrix-unassigned-inputs.csv',unused)
    conflicts=[r for r in inputs if 'CONFLICT' in r['status']]
    write_csv(args.output/'source-conflicts.csv',conflicts,list(inputs[0]))
    for mode,key in [('narrow','accept_narrow'),('1bin','accept_1bin')]:
        write_csv(args.output/f'hul-matrix-{mode}-allowed-labels.csv',[r for r in pairs if r[key]])
    summary={'source_sha256':sheet_sha256,'hul_input_groups':len(inputs),'sc_groups':22,'mrpc_groups':12,
             'linked_signal_members':len(linked_members),'pair_count':264,
             'narrow_pairs':sum(r['accept_narrow'] for r in pairs),'one_bin_pairs':sum(r['accept_1bin'] for r in pairs),
             'sc_hul_bank':'mezzanine_u','sc_channel_labels':expected_sc,
             'mrpc_hul_bank':'main_u','mrpc_channel_labels':list(range(1,13)),
             'source_conflict_groups':[r['assign'] for r in conflicts],
             'nim_links':len(links),'source_numbering_origin':'UNCONFIRMED','register_table_generated':False,
             'hardware_validation':False}
    (args.output/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    print(json.dumps(summary,indent=2))


if __name__=='__main__':main()
