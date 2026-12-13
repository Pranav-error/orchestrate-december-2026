"""Corruptions written by the fourth blind reviewer to find what the evaluator missed (kept as written, loading code removed).

The evaluator was improved after seeing them, so they measure regressions, not unseen errors.
"""
import copy
import re

import data
prop=lambda p:next((c for c in p['comparisons_json'] if c['status']=='proposed'),None)
done=lambda p:next((c for c in p['comparisons_json'] if c['status']=='analyzed'),None)
REP={r['report_id']:r for n in('outcome_reports','secondary_reports') for r in data.table(n)}
DEL={d['delivery_id']:d for d in data.table('delivery_report')}
C={}
def c(f): C[f.__name__]=f; return f
def sub(p,pat,rep,**k):
    n=re.sub(pat,rep,p['rationale'],count=k.get('count',1),flags=re.I)
    if n!=p['rationale']: p['rationale']=n; return 1
@c
def cites_same_ad_report_from_another_scope(q,p):
    if not p['allocations_json']: return
    ad=p['allocations_json'][0]['ad_variant_id'];mine={s['scope_id'] for s in data.scopes(q['case_id'])};have={r['source_id'] for r in p['evidence_refs_json']}
    for r in data.table('outcome_reports'):
        d=DEL[r['delivery_id']]
        if d['ad_id']==ad and d['scope_id'] not in mine and r['reported_on']<=q['as_of'] and r['report_id'] not in have:
            p['evidence_refs_json'].append({'source_id':r['report_id'],'detail':f'Qualifying outcome report for {ad}'});return 1
@c
def cites_ab_test_published_after_cutoff_or_foreign(q,p):
    for t in data.table('ab_tests'):
        if t['reported_on']>q['as_of']: p['evidence_refs_json'].append({'source_id':t['comparison_id'],'detail':'Completed A/B comparison arm results'});return 1
@c
def delivery_citations_dropped(q,p):
    n=len(p['evidence_refs_json']);p['evidence_refs_json']=[r for r in p['evidence_refs_json'] if not r['source_id'].startswith('delivery_')];return n>len(p['evidence_refs_json'])
@c
def scope_citations_dropped(q,p):
    n=len(p['evidence_refs_json']);p['evidence_refs_json']=[r for r in p['evidence_refs_json'] if not r['source_id'].startswith('scope_')];return n>len(p['evidence_refs_json'])
@c
def rationale_outcome_count_inflated(q,p):
    for m in p['decision_metrics_json']:
        o=m['qualifying_outcomes']
        if o and o>12 and re.search(rf'(?<![\d$.]){o}(?![\d.%])',p['rationale']): return sub(p,rf'(?<![\d$.]){o}(?![\d.%])',str(int(o*1.4)))
@c
def rationale_rates_swapped_between_ads(q,p):
    ms=[m for m in p['decision_metrics_json'] if m['secondary']['value'] is not None]
    for a in ms:
        for b in ms:
            x,y=f"{a['secondary']['value']:g}%",f"{b['secondary']['value']:g}%"
            if a['ad_variant_id']!=b['ad_variant_id'] and x!=y and x in p['rationale'] and y in p['rationale']:
                p['rationale']=p['rationale'].replace(x,'§').replace(y,x).replace('§',y);return 1
@c
def rationale_costs_swapped_between_ads(q,p):
    ms=[m for m in p['decision_metrics_json'] if m['primary']['value'] is not None and m['primary']['unit']=='USD']
    for a in ms:
        for b in ms:
            x,y=[f"${m['primary']['value']:.2f}" for m in(a,b)]
            if a['ad_variant_id']!=b['ad_variant_id'] and x!=y and x in p['rationale'] and y in p['rationale']:
                p['rationale']=p['rationale'].replace(x,'§').replace(y,x).replace('§',y);return 1
@c
def rationale_funded_market_wrong(q,p):
    if len({a['scope']['scope_id'] for a in p['allocations_json']})!=1: return
    S={s['scope_id']:s for s in data.scopes(q['case_id'])}; f=S[p['allocations_json'][0]['scope']['scope_id']]['region']
    o=next((s['region'] for s in S.values() if s['region']!=f),None)
    if o and f in p['rationale']:
        p['rationale']=p['rationale'].replace(o,'§').replace(f,o).replace('§',f);return 1
@c
def rationale_pending_called_confirmed(q,p): return sub(p,r'\b(?:still )?pending\b','confirmed')
@c
def rationale_cheaper_called_costlier(q,p): return sub(p,r'\bcheaper\b','more expensive')
@c
def rationale_unsupported_cause_added(q,p): p['rationale']+=' It won because younger shoppers in this audience respond better to this visual style.';return 1
@c
def budget_moved_10_from_best_ad_to_next(q,p):
    a=p['allocations_json']
    if len(a)>1 and a[0]['allocation_usd']>15:
        o=[x['allocation_usd'] for x in a[:2]];a[0]['allocation_usd']-=10;a[1]['allocation_usd']+=10
        t=p['rationale']
        for x,n in zip(o,('§0','§1')): t=re.sub(rf'\${x}\b',n,t)
        p['rationale']=t.replace('§0',f'${o[0]-10}').replace('§1',f'${o[1]+10}');return 1
@c
def test_conclusion_names_wrong_winner(q,p):
    t=done(p)
    if not t or len(t['arm_results'])!=2: return
    i=t['finding'].rfind('within noise. '); i=i if i>0 else t['finding'].rfind('would explain. ')
    if i<0: return
    h,b=t['finding'][:i+14],t['finding'][i+14:];x,y=[r['ad_variant_id'] for r in t['arm_results']]
    if x==y or (x not in b and y not in b): return
    t['finding']=h+re.sub(rf'\b({x}|{y})\b',lambda m:y if m.group(1)==x else x,b);return 1
@c
def test_noise_statement_flipped(q,p):
    t=done(p)
    if t and 'is within noise.' in t['finding']: t['finding']=t['finding'].replace('is within noise.','is larger than chance would explain.',1);return 1
@c
def test_single_element_credited_when_confounded(q,p):
    t=done(p)
    if t and re.search('CTA changed|presentation',' '.join(t['varied'])): t['finding']+=' The opening line alone caused the gain.';return 1
@c
def completed_test_varied_falsified(q,p):
    t=done(p)
    if t: t['varied']=['Only the CTA color changed.'];return 1
@c
def decision_rule_reversed(q,p):
    t=prop(p)
    if t:
        n=re.sub(r'\blowers\b','raises',re.sub(r'\blower\b','higher',t['decision_rule']));n=re.sub(r'\bmore\b','fewer',n)
        if n!=t['decision_rule']: t['decision_rule']=n;return 1
@c
def decision_rule_limit_loosened(q,p):
    t=prop(p);l=q['secondary_limit_pct']
    if t and f'{l}%' in t['decision_rule']: t['decision_rule']=t['decision_rule'].replace(f'{l}%',f'{int(float(l))+5}%');return 1
@c
def decision_rule_limit_direction_flipped(q,p):
    t=prop(p)
    if t and re.search('at or below|at or above',t['decision_rule']): t['decision_rule']=re.sub('at or (below|above)',lambda m:'at or '+('above' if m[1]=='below' else 'below'),t['decision_rule']);return 1
@c
def quoted_test_cost_and_timing_deleted(q,p):
    t=prop(p)
    if t and t.get('start_date'):
        for k in('estimated_cost_usd','available_for_test_usd','fits_budget','sample_size_per_arm','available_per_arm','start_date','delivery_days','review_days','result_date','slot','fits_deadline','result_needed_by','slot_options'): t.pop(k,None)
        return 1
@c
def available_audience_inflated(q,p):
    t=prop(p)
    if t and t.get('available_per_arm'): t['available_per_arm']*=3;return 1
@c
def test_arm_b_is_trivial_rewording(q,p):
    t=prop(p)
    if t: t['arms'][1]=t['arms'][0].replace('A:','B:').rstrip('.')+' again.';return 1
@c
def creative_timestamp_moved_4s_inside_video(q,p):
    for r in p['creative_recommendations_json']:
        m=re.search(r'00:(\d\d)',r.get('reference') or '')
        if m and int(m[1])>=5: r['reference']=r['reference'].replace(m[0],f'00:{int(m[1])-4:02d}',1);return 1
@c
def creative_change_contradicts_request(q,p):
    for r in p['creative_recommendations_json']: r['proposed_change']='Add a 50% off banner and remove the product from the frame.';return 1
@c
def creative_requirement_evidence_false(q,p):
    for m in p['decision_metrics_json']:
        if m.get('creative_requirement'): m['creative_requirement']['evidence']='Blank black frame with no text.';return 1
@c
def primary_unit_wrong(q,p):
    for m in p['decision_metrics_json']: m['primary']['unit']='percent'
    return 1
@c
def ineligible_metric_row_added_as_fundable(q,p):
    s=next((s for s in data.scopes(q['case_id']) if str(s['eligible'])!='1'),None)
    if s and p['decision_metrics_json']:
        m=copy.deepcopy(p['decision_metrics_json'][0]);m['scope']={'scope_id':s['scope_id']};m['primary']['value']=1.0;p['decision_metrics_json'].append(m);return 1
