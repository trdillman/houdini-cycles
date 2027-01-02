# SPDX-License-Identifier: Apache-2.0
"""Strict, side-effect-free Phase2 receipt/artifact consumer.

Recompute acceptance from actual pixels/native traces and the dedicated MCP
transcript. Claimed check booleans and hashes alone never qualify a candidate.
"""
from __future__ import annotations
import importlib.util
import copy
import json
from pathlib import Path
import re

ROOT=Path(__file__).resolve().parents[2]
_file=ROOT/'tests/e2e_viewport/phase2_artist_checks.py'
_spec=importlib.util.spec_from_file_location('_phase2_artist_checks',_file)
_checks=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(_checks)
# Keep the policy denominator independent of the producer/scorer constants.
CASES=tuple('''hud_compile focus_before focus_after navigation_reduced navigation_idle
navigation_depth hud_normal hud_lpe hud_values wire_off wire_on wire_restored
mixer_baseline mixer_exposure mixer_exposure_restore mixer_tint mixer_tint_restore
mixer_mute mixer_mute_restore mixer_solo mixer_solo_restore mixer_group_values
mixer_group_values_restore mixer_group_mute mixer_group_mute_restore mixer_group_solo
mixer_group_solo_restore mixer_reopened cop_baseline cop_changed cop_restored'''.split())
CHECKS=tuple('''mcp_gui_identity packaged_renderer_identity active_backend complete_case_artifacts
progressive_navigation_reduced progressive_idle_full_resolution nonbeauty_full_resolution
focus_click_causality wireframe_causal_restore hud_live_samples hud_compile_status hud_aov_lpe_badge
hud_actual_vram raw_aov_preservation live_cop_causal_restore mixer_light_exposure mixer_light_tint
mixer_light_mute mixer_light_solo mixer_group_exposure_tint mixer_group_mute mixer_group_solo
mixer_hip_reopen mixer_authored_usd'''.split())


def receipt_errors(data,renderer_sha256,backend):
    if not isinstance(data,dict):return ['Phase2 receipt is not an object']
    errors=[]
    def need(condition,message):
        if not condition:errors.append(message)
    need(type(data.get('schema_version')) is int and data.get('schema_version')==1 and data.get('gate')=='phase2_artist_runtime','Wrong Phase2 receipt schema/gate')
    need(data.get('passed') is True,'Phase2 artist gate did not pass')
    need(data.get('device')==backend,'Wrong actual Phase2 backend')
    need(data.get('expected_cases')==list(CASES),'Wrong exact31-case Phase2 denominator')
    need(data.get('expected_checks')==list(CHECKS),'Wrong exact24-check Phase2 denominator')
    mapping=lambda value:value if isinstance(value,dict) else {}
    checks=mapping(data.get('checks'))
    need(set(checks)==set(CHECKS) and all(checks.get(name) is True for name in CHECKS),'Missing/failed Phase2 artist check')
    hashes=mapping(data.get('renderer_binaries'))
    need(bool(hashes) and all(isinstance(v,str) for v in hashes.values()) and set(hashes.values())=={renderer_sha256},'Phase2 renderer binary identity mismatch')
    need(bool(re.fullmatch('[0-9a-f]{40}',str(data.get('source_version','')))),'Missing exact producer source SHA')
    for name in ('driver_sha256','observations_sha256','native_log_sha256','mcp_transcript_sha256'):
        need(bool(re.fullmatch('[0-9a-f]{64}',str(data.get(name,'')))),'Missing artifact digest: '+name)
    before=mapping(data.get('session_before'));after=mapping(data.get('session_after'))
    need(before.get('mode')=='houdini' and before.get('is_ui_session') is True and
         type(before.get('pid')) is int and before.get('pid',0)>0 and
         before.get('session_id')==data.get('session_id'),'Missing real requested MCP GUI identity')
    need(after.get('pid')==before.get('pid') and after.get('session_id')==before.get('session_id'),'MCP GUI identity changed')
    need(data.get('gui_launched') is False,'Phase2 producer may not launch an unleased GUI')
    need(mapping(data.get('cleanup')).get('errors')==[],'MCP owned-process cleanup failed/unreported')
    need(not data.get('error') and not data.get('timed_out'),'Phase2 runtime failed/timed out')
    runs=mapping(data.get('runs'));need(set(runs)==set(CASES),'Missing actual Phase2 run/capture')
    for name in CASES:
        run=mapping(runs.get(name))
        need(type(run.get('returncode')) is int and run.get('returncode')==0 and run.get('timed_out') is False and
             run.get('backend_verified') is True and run.get('active_backend')==backend and
             run.get('native_pid')==before.get('pid') and
             bool(re.fullmatch('[0-9a-f]{64}',str(run.get('image_sha256','')))),
             'Unattested Phase2 capture: '+name)
    return errors


def _replay_observations(observed,directory,original_package,retained_package):
    """Rebase only known retained files after validating original MCP evidence."""
    replay=copy.deepcopy(observed)
    for name in CASES:
        case=replay['cases'][name]
        for field,suffix in (('image','.png'),('display_trace','.display.log')):
            if Path(case[field]).name!=name+suffix:
                raise ValueError('Wrong recorded case filename: '+name)
            case[field]=str(directory/(name+suffix))
    panel=replay['mixer_widget']
    if Path(panel['image']).name!='mixer_panel.png':
        raise ValueError('Wrong recorded mixer panel filename')
    panel['image']=str(directory/'mixer_panel.png')
    identity=replay['identity']
    for record,field in ((identity['renderer_binary'],'path'),(identity,'mixer_implementation')):
        relative=Path(record[field]).relative_to(original_package)
        retained=(retained_package/relative).resolve()
        if not retained.is_relative_to(retained_package):
            raise ValueError('Retained implementation path escaped candidate')
        record[field]=str(retained)
    return replay


def artifact_errors(data,directory,package_dir=None):
    directory=Path(directory).resolve();errors=[]
    def load_json(path):return json.loads(path.read_text(encoding='utf-8'))
    for field,name in (('observations_sha256','artist_observations.json'),('native_log_sha256','native_render.log'),
                       ('mcp_transcript_sha256','mcp/mcp_transcript.jsonl')):
        path=directory/name
        if not path.is_file() or _checks.sha256(path)!=data.get(field):errors.append('Missing/mutated Phase2 artifact: '+name)
    driver=ROOT/'tests/e2e_viewport/phase2_artist_driver.py'
    if _checks.sha256(driver)!=data.get('driver_sha256'):errors.append('Phase2 driver differs from qualified source')
    if errors:return errors
    try:
        observed=load_json(directory/'artist_observations.json')
        if observed.get('status')!='complete' or observed.get('restore_error'):errors.append('GUI driver did not complete/restore')
        if set(observed.get('cases',{}))!=set(CASES):errors.append('Actual observation case denominator is incomplete')
        panel=observed.get('mixer_widget',{})
        panel_path=directory/'mixer_panel.png'
        if Path(panel.get('image','')).name!='mixer_panel.png' or not panel_path.is_file() or _checks.sha256(panel_path)!=panel.get('image_sha256'):
            errors.append('Missing/mutated actual mixer panel capture')
        for name in CASES:
            case=observed.get('cases',{}).get(name,{})
            for field,suffix,hashfield in (('image','.png','image_sha256'),('display_trace','.display.log','trace_sha256')):
                path=directory/(name+suffix)
                if Path(case.get(field,'')).name!=name+suffix or not path.is_file() or _checks.sha256(path)!=case.get(hashfield):
                    errors.append('Missing/mutated exact case artifact: '+name+suffix)
            if case.get('image_sha256')!=data.get('runs',{}).get(name,{}).get('image_sha256'):
                errors.append('Capture/run image digest mismatch: '+name)
        if errors:return errors
        transcript=[json.loads(line) for line in (directory/'mcp/mcp_transcript.jsonl').read_text(encoding='utf-8').splitlines()]
        pending={};completed=[];attached=False;statuses=[];initialized=False;inventory=False
        for record in transcript:
            if 'request' in record:
                request=record['request'];identifier=request['id']
                if identifier in pending:raise ValueError('Duplicate MCP request ID')
                pending[identifier]=request
            elif 'response' in record:
                response=record['response']
                if 'id' not in response:continue
                request=pending.pop(response['id'])
                if response.get('error'):raise ValueError('Dedicated MCP returned an error')
                if request['method']=='initialize':
                    initialized=response['result'].get('serverInfo',{}).get('name')=='houdinixcodex'
                if request['method']=='tools/list':
                    inventory={'session_status','session_attach','admin_exec_python'}<={item['name'] for item in response['result'].get('tools',[])}
                if request['method']!='tools/call':continue
                tool=request['params']['name']
                if tool=='proof_session_launch':raise ValueError('Gate launched an unleased GUI')
                result=response['result']
                payload=json.loads(result['content'][0]['text'])
                if result.get('isError') or payload.get('ok') is not True:raise ValueError('Dedicated MCP tool failed')
                value=payload.get('result',{})
                if tool=='session_status':statuses.append(value)
                if tool=='session_attach':
                    attached=(request['params']['arguments'].get('target')==data.get('session_id') and
                              request['params']['arguments'].get('agent_id')==data.get('agent_id') and
                              request['params']['arguments'].get('require_ui') is True and value.get('attached') is True and
                              value.get('session',{}).get('pid')==data.get('session_before',{}).get('pid') and
                              value.get('session',{}).get('is_ui_session') is True and value.get('session',{}).get('mode')=='houdini')
                if tool=='admin_exec_python' and isinstance(value.get('result'),dict) and value['result'].get('status')=='complete':
                    completed.append(value['result'])
        if pending:raise ValueError('Incomplete MCP request/response transcript')
        if not initialized or not inventory or len(statuses)<2 or statuses[0]!=data.get('session_before') or statuses[-1]!=data.get('session_after'):
            raise ValueError('Claimed GUI/server identity differs from dedicated MCP transcript')
        if not attached or not completed or completed[-1]!=observed:raise ValueError('Observations differ from actual attached MCP GUI result')
        original_package=Path(data['package_dir'])
        retained_package=Path(package_dir if package_dir is not None else data['package_dir']).resolve()
        replay=_replay_observations(observed,directory,original_package,retained_package)
        checks,metrics=_checks.score(replay,data['session_before'],data['renderer_binaries'],retained_package,
                                     data['device'],(directory/'native_render.log').read_text(encoding='utf-8'))
        errors.extend('Recomputed Phase2 behavior failed: '+name for name in CHECKS if checks.get(name) is not True)
    except Exception as error:
        errors.append('Cannot independently verify Phase2 artifacts: '+str(error))
    return errors
