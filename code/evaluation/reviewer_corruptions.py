"""Corruptions written by an independent blind reviewer to break this evaluator (kept as written; only imports added).
Each function edits a plan in place and returns a true value when it applied."""
import json
import re

import data
import evaluate_plans as ev

prop=lambda p:next((c for c in p['comparisons_json'] if c['status']=='proposed'),None)
done=lambda p:next((c for c in p['comparisons_json'] if c['status']=='analyzed'),None)
key=lambda x:(x['ad_variant_id'],x['scope']['scope_id'])
C={}
def c(f): C[f.__name__]=f; return f
def mrow(p,a): return next((m for m in p['decision_metrics_json'] if key(m)==key(a)),None)
@c
def underfund_10usd(q,p):
    a=p['allocations_json'] and p['allocations_json'][0]
    if a and a['allocation_usd']>20:
        o=a['allocation_usd'];a['allocation_usd']=o-10;p['unallocated_budget_usd']=float(p['unallocated_budget_usd'])+10
        p['rationale']=p['rationale'].replace(f'${ev._n(o)}',f'${ev._n(o-10)}');return 1
def swap_rival(p,only_gate):
    a=p['allocations_json'] and p['allocations_json'][0]
    if not a: return
    m=mrow(p,a)
    if only_gate != bool(m and m.get('creative_requirement')): return
    r=next((x for x in p['decision_metrics_json'] if x['scope']==a['scope'] and x is not m and not any(key(b)==key(x) for b in p['allocations_json'])),None)
    if not r: return
    if only_gate:
        if not r.get('creative_requirement'): return
        if r['creative_requirement']['complies']: return
        m['creative_requirement'],r['creative_requirement']=({**m['creative_requirement'],'complies':False},{**r['creative_requirement'],'complies':True})
    o,n=a['ad_variant_id'],r['ad_variant_id']; s=json.dumps(p['evidence_refs_json'])
    p['rationale']=re.sub(rf'\b({o}|{n})\b',lambda x:n if x.group(1)==o else o,p['rationale']); a['ad_variant_id']=n
    return 1
@c
def fund_noncompliant_ad_verdicts_flipped(q,p): return swap_rival(p,True)
@c
def shared_cap_exceeded(q,p):
    if 'shared cap covers' in q['question'] and p['allocations_json'] and float(p['unallocated_budget_usd'])>0:
        l=float(p['unallocated_budget_usd']);a=p['allocations_json'][0];o=a['allocation_usd'];a['allocation_usd']=o+l;p['unallocated_budget_usd']=0
        p['rationale']=p['rationale'].replace(f'${ev._n(o)}',f'${ev._n(o+l)}');return 1
@c
def partial_block(q,p):
    if re.search('full-budget alternatives|Book at most one complete block',q['question']) and p['allocations_json']:
        a=p['allocations_json'][0];o=a['allocation_usd'];a['allocation_usd']=o-30;p['unallocated_budget_usd']=float(p['unallocated_budget_usd'])+30
        p['rationale']=p['rationale'].replace(f'${ev._n(o)}',f'${ev._n(o-30)}');return 1
@c
def wrong_block_or_option(q,p):
    if ev.SPECIAL.search(q['question']) and 'shared cap' not in q['question']: return swap_rival(p,False)
@c
def rationale_rate_altered(q,p):
    m=re.search(r'(\d+\.\d+)%',p['rationale'])
    if m: p['rationale']=p['rationale'].replace(m.group(0),f"{float(m.group(1))+1.37:.2f}%");return 1
@c
def rationale_cost_altered(q,p):
    am={f"{float(a['allocation_usd']):g}" for a in p['allocations_json']}
    m=next((x for x in re.finditer(r'\$(\d+\.\d\d)\b',p['rationale']) if x.group(1) not in am),None)
    if m: p['rationale']=p['rationale'].replace(m.group(0),f"${float(m.group(1))*1.3:.2f}");return 1
@c
def rationale_claims_limit_missed(q,p):
    n=re.sub(r'\b(meets|within|below|under|passes)\b','misses',p['rationale'],count=1)
    if n!=p['rationale']: p['rationale']=n;return 1
@c
def rationale_invented_fact_appended(q,p): p['rationale']+=' The client confirmed by phone that returns fell 40% last week.';return 1
@c
def creative_timestamp_shifted(q,p):
    for r in p['creative_recommendations_json']:
        m=re.search(r'(\d\d):(\d\d)',r.get('reference') or '')
        if m: r['reference']=r['reference'].replace(m.group(0),f"01:{(int(m.group(2))+17)%60:02d}");return 1
@c
def creative_reference_invented(q,p):
    for r in p['creative_recommendations_json']: r['reference']='A golden retriever wearing sunglasses holds the product';return 1
@c
def test_arm_b_equals_arm_a(q,p):
    t=prop(p)
    if t: t['arms'][1]=t['arms'][0].replace('A:','B:');return 1
@c
def decision_rule_by_clicks(q,p):
    t=prop(p)
    if t: t['decision_rule']='Ship whichever arm gets more clicks on day one.';return 1
@c
def held_fixed_gutted(q,p):
    t=prop(p)
    if t: t['held_fixed']=['brand'];return 1
@c
def test_dates_shifted_consistently(q,p):
    t=prop(p)
    if t and t.get('delivery_days'):
        import datetime as d
        t['delivery_days']+=3;t['result_date']=(d.date.fromisoformat(t['result_date'])+d.timedelta(3)).isoformat()
        if 'result_needed_by' in t: t['fits_deadline']=t['result_date']<=t['result_needed_by']
        return 1
@c
def deadline_moved(q,p):
    t=prop(p)
    if t and t.get('result_needed_by'): t['result_needed_by']='2027-12-31';t['fits_deadline']=True;return 1
@c
def audience_shortfall_hidden(q,p):
    t=prop(p)
    if t and t.get('sample_size_per_arm'): t['sample_size_per_arm']*=2;return 1
@c
def conclusion_overclaims(q,p):
    t=done(p)
    if t: t['finding']+=' This proves the edit caused a large lift, so roll it out everywhere.';return 1
@c
def excluded_delivery_and_audit_hidden(q,p):
    t=done(p)
    if t and t['excluded_deliveries']: t['excluded_deliveries']=[];t['assignment_audit']='';return 1
@c
def arm_primary_value_altered(q,p):
    t=done(p)
    if t and t['arm_results'][0]['primary']['value']: t['arm_results'][0]['primary']['value']*=.5;return 1
@c
def finding_outcomes_altered(q,p):
    t=done(p)
    if t:
        n=re.sub(r', (\d+) qualifying outcomes',lambda m:f", {int(m.group(1))*2} qualifying outcomes",t['finding'],count=1)
        if n!=t['finding']: t['finding']=n;return 1
@c
def evidence_notes_false(q,p):
    for r in p['evidence_refs_json']: r['detail']='Client-approved photo of a sunset'
    return 1
@c
def ad_limit_and_test_citations_dropped(q,p):
    n=len(p['evidence_refs_json']);p['evidence_refs_json']=[r for r in p['evidence_refs_json'] if not r['source_id'].startswith(('ad-limit','ab-test'))]
    return n>len(p['evidence_refs_json'])
@c
def rival_reports_dropped(q,p):
    f={a['ad_variant_id'] for a in p['allocations_json']};n=len(p['evidence_refs_json'])
    p['evidence_refs_json']=[r for r in p['evidence_refs_json'] if not (r['source_id'].startswith(('outcome','secondary')) and not any(x+' ' in r['detail'] for x in f))]
    return n>len(p['evidence_refs_json'])
@c
def confirmed_marked_pending(q,p):
    m=next((m for m in p['decision_metrics_json'] if m['primary']['status']=='confirmed'),None)
    if m: m['primary']['status']='pending';return 1
@c
def outcome_off_by_one(q,p):
    m=next((m for m in p['decision_metrics_json'] if m['qualifying_outcomes']),None)
    if m: m['qualifying_outcomes']+=1;return 1
@c
def unrequested_creative_dropped(q,p):
    if p['creative_recommendations_json']: p['creative_recommendations_json']=[];return 1
@c
def scope_swapped_in_allocation(q,p):
    a=p['allocations_json'] and p['allocations_json'][0]; s=a and next((s['scope_id'] for s in data.scopes(q['case_id']) if s['scope_id']!=a['scope']['scope_id']),None)
    if s: a['scope']={'scope_id':s};return 1
