#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Qualify Phase2 through an already leased, disposable Windows H21 MCP GUI.

Never launches Houdini or obtains a GPU lease. The orchestrator must launch the
exact staged package and bridge, set the documented process-local env markers,
and supply its actual session id. Missing tools/bridge/cases fail qualification.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'tests/harness'))
from houdini_mcp_stdio import HoudiniMcpStdio
from native_gate_artifacts import renderer_binary_hashes
from phase2_artist_checks import CASES,CHECKS,score


def run(args):
    out=args.output_dir.resolve();out.mkdir(parents=True,exist_ok=False)
    package=args.package_dir.resolve()
    receipt={'schema_version':1,'gate':'phase2_artist_runtime','device':args.device,'passed':False,
             'package_dir':str(package),'session_id':args.session_id,'agent_id':args.agent_id,
             'checks':dict.fromkeys(CHECKS,False),'expected_cases':list(CASES),'expected_checks':list(CHECKS),
             'gui_launched':False,'gui_left_running':None,'gui_close_owned_by_orchestrator':True,
             'runs':{},'cleanup':{'errors':[]}}
    def write():
        (out/'phase2_artist_receipt.json').write_text(json.dumps(receipt,indent=2),encoding='utf-8')
    write();mcp=None;observed={};session={};native=''
    try:
        if os.name!='nt':raise RuntimeError('This artist gate currently targets Windows H21 only')
        receipt['renderer_binaries']=renderer_binary_hashes(package)
        receipt['source_version']=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
        for path in (args.native_log,args.display_trace):
            if not path.is_file():raise RuntimeError('Launch the leased GUI with its native diagnostics first: '+str(path))
        native_offset=args.native_log.stat().st_size
        config={'output_dir':str(out),'package_dir':str(package),'device':args.device,'run_token':args.run_token,
                'display_trace':str(args.display_trace.resolve()),'preference_root':str(args.preference_root.resolve())}
        driver=Path(__file__).with_name('phase2_artist_driver.py')
        receipt['driver_sha256']=hashlib.sha256(driver.read_bytes()).hexdigest()
        with HoudiniMcpStdio(args.mcp_config,out/'mcp',timeout=60) as mcp:
            initialized=mcp.request('initialize',{'protocolVersion':'2025-03-26','capabilities':{},
                                                'clientInfo':{'name':'cycles-phase2-artist','version':'1'}})
            if initialized['serverInfo']['name']!='houdinixcodex':raise RuntimeError('Not the dedicated Houdini MCP server')
            tools=mcp.request('tools/list')['tools']
            if not {'session_status','session_attach','admin_exec_python'}<={t['name'] for t in tools}:
                raise RuntimeError('Dedicated MCP lacks required session/admin surfaces')
            session=mcp.call('session_status');receipt['session_before']=session
            if session.get('session_id')!=args.session_id or session.get('mode')!='houdini' or session.get('is_ui_session') is not True:
                raise RuntimeError('MCP is not attached to the requested real Houdini GUI')
            attached=mcp.call('session_attach',{'target':args.session_id,'require_ui':True,'agent_id':args.agent_id})
            receipt['attachment']=attached
            if not attached.get('attached') or attached.get('session',{}).get('pid')!=session.get('pid'):
                raise RuntimeError('Session attachment identity changed')
            code=('import importlib.util,sys\n'
                  'sys.path.insert(0,'+repr(str(driver.parent))+')\n'
                  'spec=importlib.util.spec_from_file_location("cycles_phase2_artist_gate",'+repr(str(driver))+')\n'
                  'module=importlib.util.module_from_spec(spec)\n'
                  'sys.modules[spec.name]=module\nspec.loader.exec_module(module)\n'
                  'result=module.start('+repr(config)+')\n')
            scheduled=mcp.call('admin_exec_python',{'code':code})
            if scheduled.get('result',{}).get('scheduled') is not True:
                raise RuntimeError('Bounded live GUI driver was not scheduled')
            deadline=time.monotonic()+args.timeout
            while time.monotonic()<deadline:
                response=mcp.call('admin_exec_python',{'code':'import sys\nresult=sys.modules["cycles_phase2_artist_gate"].status()'})
                observed=response.get('result') or {}
                receipt['observed_status']=observed.get('status');receipt['completed_cases']=sorted(observed.get('cases',{}));write()
                if observed.get('status') in ('complete','failed'):break
                time.sleep(1)
            else:
                receipt['timed_out']=True
                mcp.call('admin_exec_python',{'code':'import sys\nsys.modules["cycles_phase2_artist_gate"]._driver.fail(RuntimeError("Phase2 gate timed out"))'})
                raise TimeoutError('Phase2 artist gate exceeded its bound')
            receipt['session_after']=mcp.call('session_status')
            if receipt['session_after'].get('pid')!=session.get('pid'):raise RuntimeError('GUI process changed during acceptance')
            receipt['gui_left_running']=receipt['session_after'].get('is_ui_session') is True
        receipt['cleanup']=mcp.cleanup
        receipt['mcp_transcript_sha256']=hashlib.sha256((out/'mcp/mcp_transcript.jsonl').read_bytes()).hexdigest()
        with args.native_log.open('rb') as stream:
            stream.seek(native_offset);native=stream.read().decode('utf-8',errors='replace')
        (out/'native_render.log').write_text(native,encoding='utf-8')
        receipt['native_log_sha256']=hashlib.sha256((out/'native_render.log').read_bytes()).hexdigest()
        (out/'artist_observations.json').write_text(json.dumps(observed,indent=2),encoding='utf-8')
        receipt['observations_sha256']=hashlib.sha256((out/'artist_observations.json').read_bytes()).hexdigest()
        receipt['checks'],receipt['metrics']=score(observed,session,receipt['renderer_binaries'],package,args.device,native)
        verified=receipt['checks']['active_backend']
        receipt['runs']={name:{'returncode':0 if observed.get('status')=='complete' else None,
          'timed_out':False,'backend_verified':verified,'active_backend':args.device if verified else None,
          'native_pid':session.get('pid'),'image_sha256':case['image_sha256']}
          for name,case in observed.get('cases',{}).items()}
        receipt['passed']=(observed.get('status')=='complete' and not observed.get('restore_error') and
                           not receipt['cleanup'].get('errors') and all(receipt['checks'].values()))
    except Exception as error:
        receipt['error']=str(error);receipt['traceback']=traceback.format_exc()
        if mcp is not None:receipt['cleanup']=mcp.cleanup
        if observed:receipt['last_observations']=observed
    write()
    return receipt


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package-dir',type=Path,required=True)
    parser.add_argument('--mcp-config',type=Path,required=True,help='Task-local JSON command argument array and env for dedicated stdio MCP')
    parser.add_argument('--session-id',required=True)
    parser.add_argument('--agent-id',required=True,help='Agent id holding the existing MCP GUI lease')
    parser.add_argument('--run-token',required=True,help='Must match HC_ARTIST_ACCEPTANCE_SESSION in the leased GUI')
    parser.add_argument('--preference-root',type=Path,required=True,help='Exact task-local HOUDINI_USER_PREF_DIR of the leased GUI')
    parser.add_argument('--device',choices=('CPU','CUDA','OPTIX','HIP','METAL'),required=True)
    parser.add_argument('--display-trace',type=Path,required=True)
    parser.add_argument('--native-log',type=Path,required=True)
    parser.add_argument('--output-dir',type=Path,required=True)
    parser.add_argument('--timeout',type=float,default=900)
    args=parser.parse_args()
    receipt=run(args)
    print(json.dumps({'passed':receipt['passed'],'checks':receipt['checks'],'error':receipt.get('error'),
                      'receipt':str(args.output_dir/'phase2_artist_receipt.json')}))
    return 0 if receipt['passed'] else 1


if __name__=='__main__':raise SystemExit(main())
