# SPDX-License-Identifier: Apache-2.0
"""Host codec/policy negative controls; never substitutes for a live GUI gate."""
import copy
from pathlib import Path
import struct
import sys
import zlib
import pytest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'tools/package'))
sys.path.insert(0,str(ROOT/'tests/e2e_viewport'))
import phase2_artist_qualification as policy
import phase2_artist_checks as pixels


def png_bytes(width,height,raw,channels,filter_):
    def chunk(kind,value):return struct.pack('>I',len(value))+kind+value+struct.pack('>I',zlib.crc32(kind+value))
    stride=width*channels;filtered=bytearray();previous=bytes(stride)
    for y in range(height):
        row=raw[y*stride:(y+1)*stride];filtered.append(filter_)
        for x,value in enumerate(row):
            a=row[x-channels] if x>=channels else 0;b=previous[x];c=previous[x-channels] if x>=channels else 0
            if filter_==0:predict=0
            elif filter_==1:predict=a
            elif filter_==2:predict=b
            elif filter_==3:predict=(a+b)//2
            else:
                p=a+b-c;pa,pb,pc=abs(p-a),abs(p-b),abs(p-c)
                predict=a if pa<=pb and pa<=pc else b if pb<=pc else c
            filtered.append((value-predict)&255)
        previous=row
    return b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',width,height,8,2 if channels==3 else 6,0,0,0))+chunk(b'IDAT',zlib.compress(filtered))+chunk(b'IEND',b'')


@pytest.mark.parametrize('filter_',range(5))
@pytest.mark.parametrize('channels',(3,4))
def test_png_decoder_reads_all_qt_row_filters_without_flipping(tmp_path,filter_,channels):
    raw=bytes((i*13+31)%256 for i in range(17*9*channels))
    path=tmp_path/'codec-only.png';path.write_bytes(png_bytes(17,9,raw,channels,filter_))
    w,h,actual=pixels.read_png(path)
    assert (w,h)==(17,9)
    assert actual==bytes(v for i,v in enumerate(raw) if i%channels<3)
    path.write_bytes(path.read_bytes()[:-5]+b'xxxxx')
    with pytest.raises((ValueError,struct.error)):pixels.read_png(path)


def text_image(lines):
    w,h=800,500;image=bytearray([7,8,11]*(w*h));x,y=20,30
    def set_pixel(x,y,rgb):image[(y*w+x)*3:(y*w+x+1)*3]=bytes(rgb)
    for yy in range(y,y+100):
        for xx in range(x,x+4):set_pixel(xx,yy,(235,100,23))
    for row,text in enumerate(lines):
        for column,char in enumerate(text):
            for gy,bits in enumerate(pixels.GLYPHS[char]):
                for gx in range(5):
                    if bits&(1<<(4-gx)):
                        for dx in range(2):
                            for dy in range(2):set_pixel(x+12+column*12+gx*2+dx,y+12+row*18+gy*2+dy,(240,244,250))
    return w,h,bytes(image)


def test_hud_rejects_wrong_numeric_value_despite_matching_all_other_text():
    expected=['CYCLES | OPTIX','SAMPLE 32/32']
    batch={'fields':{'width':'600','height':'100'},'lines':dict(enumerate(expected))}
    assert pixels.match_hud(text_image(expected),[batch],lambda b:True)['matched']
    assert not pixels.match_hud(text_image(['CYCLES | OPTIX','SAMPLE 32/33']),[batch],lambda b:True)['matched']


def test_hud_rejects_missing_aov_label_despite_matching_numeric_rows():
    expected=['CYCLES | OPTIX','AOV LPE_DIRECT','SAMPLE 32/32']
    batch={'fields':{'width':'600','height':'100'},'lines':dict(enumerate(expected))}
    assert pixels.match_hud(text_image(expected),[batch],lambda b:True)['matched']
    assert not pixels.match_hud(text_image([expected[0],' '*len(expected[1]),expected[2]]),[batch],lambda b:True)['matched']


def valid_metadata():
    session={'mode':'houdini','is_ui_session':True,'pid':1234,'session_id':'houdini-1234'}
    return {'schema_version':1,'gate':'phase2_artist_runtime','passed':True,'device':'OPTIX',
      'source_version':'a'*40,'driver_sha256':'b'*64,'observations_sha256':'b'*64,'native_log_sha256':'b'*64,
      'mcp_transcript_sha256':'b'*64,'checks':dict.fromkeys(policy.CHECKS,True),
      'expected_cases':list(policy.CASES),'expected_checks':list(policy.CHECKS),
      'renderer_binaries':{'renderer/hdCycles.dll':'c'*64},'session_id':'houdini-1234',
      'session_before':session,'session_after':dict(session),'gui_launched':False,'cleanup':{'errors':[]},
      'runs':{name:{'returncode':0,'timed_out':False,'backend_verified':True,'active_backend':'OPTIX',
                    'native_pid':1234,'image_sha256':'b'*64} for name in policy.CASES}}


def test_full_metadata_still_cannot_pass_without_actual_artifacts(tmp_path):
    data=valid_metadata()
    assert not policy.receipt_errors(data,'c'*64,'OPTIX')
    assert policy.artifact_errors(data,tmp_path)
    assert len(policy.CASES)==31 and len(policy.CHECKS)==24
    assert policy.CASES==pixels.CASES and policy.CHECKS==pixels.CHECKS


@pytest.mark.parametrize('edit',[
    lambda d:d['checks'].pop('hud_actual_vram'),
    lambda d:d['runs'].pop('mixer_group_solo'),
    lambda d:d['runs']['focus_after'].update(backend_verified=False),
    lambda d:d['runs']['focus_after'].update(returncode=False),
    lambda d:d['session_after'].update(pid=4321),
    lambda d:d['session_before'].update(mode='mock'),
    lambda d:d['cleanup']['errors'].append('owned cleanup failed'),
    lambda d:d.update(renderer_binaries={'x':'d'*64}),
    lambda d:d.update(checks=None),
])
def test_strict_consumer_rejects_missing_or_false_runtime_evidence(edit):
    data=copy.deepcopy(valid_metadata());edit(data)
    assert policy.receipt_errors(data,'c'*64,'OPTIX')


def test_replay_rebases_only_known_retained_files_and_keeps_mcp_result_unchanged(tmp_path):
    original=tmp_path/'old-package';retained=tmp_path/'retained-package';packet=tmp_path/'packet'
    observed={'cases':{name:{'image':str(tmp_path/'old-output'/(name+'.png')),
                  'display_trace':str(tmp_path/'old-output'/(name+'.display.log'))} for name in policy.CASES},
              'mixer_widget':{'image':str(tmp_path/'old-output/mixer_panel.png')},
              'identity':{'renderer_binary':{'path':str(original/'render/hdCycles.dll')},
                          'mixer_implementation':str(original/'python/cycles_houdini/light_mixer.py')}}
    before=copy.deepcopy(observed)
    replay=policy._replay_observations(observed,packet,original,retained)
    assert observed==before
    assert replay['cases']['focus_after']['image']==str(packet/'focus_after.png')
    assert replay['identity']['renderer_binary']['path']==str(retained/'render/hdCycles.dll')
    observed['identity']['renderer_binary']['path']=str(tmp_path/'unrelated/hdCycles.dll')
    with pytest.raises(ValueError):policy._replay_observations(observed,packet,original,retained)
