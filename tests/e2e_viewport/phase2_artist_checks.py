# SPDX-License-Identifier: Apache-2.0
"""Independent pixel/telemetry scorer. No renderer or GUI is launched here."""
from __future__ import annotations
import hashlib
import math
from pathlib import Path
import re
import struct
import zlib

CASES = ('hud_compile','focus_before','focus_after','navigation_reduced','navigation_idle',
         'navigation_depth','hud_normal','hud_lpe','hud_values','wire_off','wire_on','wire_restored',
         'mixer_baseline','mixer_exposure','mixer_exposure_restore','mixer_tint','mixer_tint_restore',
         'mixer_mute','mixer_mute_restore','mixer_solo','mixer_solo_restore',
         'mixer_group_values','mixer_group_values_restore','mixer_group_mute','mixer_group_mute_restore',
         'mixer_group_solo','mixer_group_solo_restore','mixer_reopened','cop_baseline','cop_changed','cop_restored')
CHECKS = ('mcp_gui_identity','packaged_renderer_identity','active_backend','complete_case_artifacts',
          'progressive_navigation_reduced','progressive_idle_full_resolution','nonbeauty_full_resolution',
          'focus_click_causality','wireframe_causal_restore','hud_live_samples','hud_compile_status',
          'hud_aov_lpe_badge','hud_actual_vram','raw_aov_preservation','live_cop_causal_restore',
          'mixer_light_exposure','mixer_light_tint','mixer_light_mute','mixer_light_solo',
          'mixer_group_exposure_tint','mixer_group_mute','mixer_group_solo','mixer_hip_reopen','mixer_authored_usd')


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_png(path):
    """Decode actual Qt RGB/RGBA 8-bit PNGs without a subprocess/dependency."""
    data=Path(path).read_bytes()
    if data[:8]!=b'\x89PNG\r\n\x1a\n':raise ValueError('Not a PNG')
    pos=8;compressed=bytearray();width=height=channels=0
    while pos<len(data):
        length=struct.unpack_from('>I',data,pos)[0];kind=data[pos+4:pos+8]
        chunk=data[pos+8:pos+8+length]
        checksum=struct.unpack_from('>I',data,pos+8+length)[0]
        if zlib.crc32(kind+chunk)!=checksum:raise ValueError('PNG CRC mismatch')
        if kind==b'IHDR':
            width,height,depth,color,compression,filter_,interlace=struct.unpack('>IIBBBBB',chunk)
            if depth!=8 or color not in (2,6) or compression or filter_ or interlace:
                raise ValueError('Expected noninterlaced Qt RGB/RGBA8 PNG')
            channels=3 if color==2 else 4
            if width*height>16000000 or not width or not height:raise ValueError('Invalid screenshot dimensions')
        elif kind==b'IDAT':compressed.extend(chunk)
        elif kind==b'IEND':break
        pos+=length+12
    stride=width*channels;expected=(stride+1)*height
    raw=zlib.decompressobj().decompress(compressed,expected+1)
    if len(raw)!=expected:raise ValueError('PNG decoded length mismatch')
    output=bytearray(width*height*3);previous=bytearray(stride);cursor=0
    for y in range(height):
        filter_=raw[cursor];cursor+=1;row=bytearray(raw[cursor:cursor+stride]);cursor+=stride
        if filter_>4:raise ValueError('Invalid PNG row filter')
        for x in range(stride):
            a=row[x-channels] if x>=channels else 0;b=previous[x];c=previous[x-channels] if x>=channels else 0
            if filter_==1:predict=a
            elif filter_==2:predict=b
            elif filter_==3:predict=(a+b)//2
            elif filter_==4:
                p=a+b-c;pa,pb,pc=abs(p-a),abs(p-b),abs(p-c)
                predict=a if pa<=pb and pa<=pc else b if pb<=pc else c
            else:predict=0
            row[x]=(row[x]+predict)&255
        for x in range(width):output[(y*width+x)*3:(y*width+x+1)*3]=row[x*channels:x*channels+3]
        previous=row
    return width,height,bytes(output)


def roi(image):
    w,h,pixels=image
    return [pixels[(y*w+x)*3+c]/255 for y in range(int(h*.45),int(h*.75))
            for x in range(int(w*.35),int(w*.65)) for c in range(3)]


def rms(a,b):
    if len(a)!=len(b) or not a:raise ValueError('Mismatched/empty viewport crops')
    return math.sqrt(sum((x-y)**2 for x,y in zip(a,b))/len(a))


def causal(images,base,edited,restored):
    signal=rms(roi(images[base]),roi(images[edited]));noise=rms(roi(images[base]),roi(images[restored]))
    return {'passed':signal>.01 and noise<max(.006,signal*.2),'signal_rms':signal,'restored_rms':noise}


def sharpness(image):
    w,h,p=image;total=0;count=0
    for y in range(int(h*.45),int(h*.75)):
        for x in range(int(w*.35),int(w*.65)):
            i=(y*w+x)*3
            for c in range(3):total+=abs(4*p[i+c]-p[i-3+c]-p[i+3+c]-p[i-3*w+c]-p[i+3*w+c]);count+=1
    return total/(count*255)


_LETTERS = ((14,17,17,31,17,17,17),(30,17,17,30,17,17,30),(14,17,16,16,16,17,14),
 (30,17,17,17,17,17,30),(31,16,16,30,16,16,31),(31,16,16,30,16,16,16),(14,17,16,23,17,17,15),
 (17,17,17,31,17,17,17),(31,4,4,4,4,4,31),(7,2,2,2,18,18,12),(17,18,20,24,20,18,17),
 (16,16,16,16,16,16,31),(17,27,21,21,17,17,17),(17,25,25,21,19,19,17),(14,17,17,17,17,17,14),
 (30,17,17,30,16,16,16),(14,17,17,17,21,18,13),(30,17,17,30,20,18,17),(15,16,16,14,1,1,30),
 (31,4,4,4,4,4,4),(17,17,17,17,17,17,14),(17,17,17,17,17,10,4),(17,17,17,21,21,21,10),
 (17,17,10,4,10,17,17),(17,17,10,4,4,4,4),(31,1,2,4,8,16,31))
_DIGITS=((14,17,19,21,25,17,14),(4,12,4,4,4,4,14),(14,17,1,2,4,8,31),(30,1,1,14,1,1,30),
 (2,6,10,18,31,2,2),(31,16,16,30,1,1,30),(14,16,16,30,17,17,14),(31,1,2,4,8,8,8),
 (14,17,17,14,17,17,14),(14,17,17,15,1,1,14))
GLYPHS=dict(zip('ABCDEFGHIJKLMNOPQRSTUVWXYZ',_LETTERS))|dict(zip('0123456789',_DIGITS))|{
 ' ':(0,)*7,'.':(0,0,0,0,0,12,12),':':(0,12,12,0,12,12,0),'/':(1,1,2,4,8,16,16),
 '-':(0,0,0,31,0,0,0),'_':(0,0,0,0,0,0,31),'?':(14,17,1,2,4,0,4),
 '%':(17,2,4,8,17,0,0),'|':(4,)*7,'(':(2,4,8,8,8,4,2),')':(8,4,2,2,2,4,8)}


def hud_batches(trace):
    batches=[];current=None
    for line in trace.splitlines():
        if 'event=viewport_hud_composited ' in line:
            current={'fields':dict(re.findall(r'(\w+)=([^ ]+)',line)),'lines':{}};batches.append(current)
        elif current is not None and 'event=viewport_hud_sources ' in line:
            current['fields'].update(dict(re.findall(r'(\w+)=([^ ]+)',line)))
        elif current is not None and 'event=viewport_hud_text ' in line:
            hit=re.search(r'line=(\d+) text_hex=([0-9a-f]+)',line)
            if hit:current['lines'][int(hit[1])]=bytes.fromhex(hit[2]).decode('utf-8')
    return [b for b in batches if b['lines']]


def match_hud(image,batches,predicate):
    """Read complete text rows, including source-valued numeric digits."""
    w,h,p=image
    def ink(x,y):
        r,g,b=p[(y*w+x)*3:(y*w+x+1)*3];return min(r,g,b)>140 and max(r,g,b)-min(r,g,b)<55
    def accent(x,y):
        r,g,b=p[(y*w+x)*3:(y*w+x+1)*3];return r>130 and r-g>24 and g-b>12
    for batch in reversed(batches[-40:]):
        if not predicate(batch):continue
        for y in range(2,min(h//3,180)):
            for x in range(2,min(w//4,180)):
                if not accent(x,y) or accent(x-1,y) or accent(x,y-1):continue
                if not all(accent(x,y+dy) for dy in (8,16,24,32)):continue
                for scale in (1,.75,1.25,1.5,2):
                    if x+float(batch['fields']['width'])*scale>=w or y+float(batch['fields']['height'])*scale>=h:continue
                    correct=total=0;source_glyphs_exact=True;row_scores=[]
                    for row,text in batch['lines'].items():
                        row_correct=row_total=0
                        for column,char in enumerate(text):
                            observed=[]
                            for gy,bits in enumerate(GLYPHS.get(char,(14,17,1,2,4,0,4))):
                                observed_bits=0
                                for gx in range(5):
                                    px=x+round(scale*(12+column*12+gx*2+1))
                                    py=y+round(scale*(12+row*18+gy*2+1))
                                    present=ink(px,py)
                                    if present:observed_bits|=1<<(4-gx)
                                    same=present==bool(bits&(1<<(4-gx)))
                                    correct+=same;total+=1;row_correct+=same;row_total+=1
                                observed.append(observed_bits)
                            if char!=' ':
                                distances={candidate:sum((a^b).bit_count() for a,b in zip(observed,pattern))
                                           for candidate,pattern in GLYPHS.items()}
                                expected_char=char if char in GLYPHS else '?'
                                expected=distances[expected_char]
                                source_glyphs_exact &= expected<=2 and all(expected<distance for other,distance in distances.items() if other!=expected_char)
                        row_scores.append(row_correct/row_total)
                    score=correct/total
                    if min(row_scores)>=.92 and source_glyphs_exact:return {'matched':True,'glyph_score':score,'numeric_glyphs_exact':True,'source_text_exact':True,'fields':batch['fields'],'lines':batch['lines'],'origin':[x,y],'scale':scale}
    return {'matched':False}


def score(observed,session,expected_binaries,package,device,native_log):
    checks={name:False for name in CHECKS};metrics={};cases=observed.get('cases',{})
    identity=observed.get('identity',{});package=Path(package).resolve()
    checks['mcp_gui_identity']=(session.get('is_ui_session') is True and session.get('mode')=='houdini'
       and session.get('pid')==identity.get('pid') and str(session.get('application_version','')).startswith('21.'))
    binary=identity.get('renderer_binary',{});path=Path(binary.get('path','')).resolve()
    mixer=Path(identity.get('mixer_implementation','')).resolve()
    checks['packaged_renderer_identity']=(path.is_relative_to(package) and binary.get('sha256') in expected_binaries.values()
       and path.is_file() and sha256(path)==binary.get('sha256') and mixer.is_relative_to(package)
       and mixer.is_file() and sha256(mixer)==identity.get('mixer_sha256'))
    backends=re.findall(r'HDCYCLES_ACTIVE_RENDER backend=(\w+) shading=(\w+)\b',native_log)
    checks['active_backend']=bool(backends) and all(value==(device,'SVM') for value in backends)
    images={};traces={};artifacts_ok=set(cases)==set(CASES)
    for name in CASES:
        if name not in cases:continue
        case=cases[name];image=Path(case['image']);trace=Path(case['display_trace'])
        if sha256(image)!=case['image_sha256'] or sha256(trace)!=case['trace_sha256']:raise ValueError('Case artifact hash mismatch: '+name)
        images[name]=read_png(image);traces[name]=trace.read_text(encoding='utf-8')
        artifacts_ok &= 'cycles' in case.get('renderer','').lower()
        if name not in ('hud_compile','navigation_reduced'):
            artifacts_ok &= bool(re.search(r'event=display_driver_upload_success_resource_published .*converged=1\b',traces[name]))
    checks['complete_case_artifacts']=bool(artifacts_ok)
    if not artifacts_ok:
        metrics['missing_cases']=sorted(set(CASES)-set(cases));return checks,metrics
    layout=lambda name:[tuple(map(int,groups)) for groups in re.findall(r'event=display_driver_upload_success_resource_published source_width=(\d+) source_height=(\d+) display_width=(\d+) display_height=(\d+) beauty=(\d+)',traces[name])]
    reduced=layout('navigation_reduced');idle=layout('navigation_idle');depth=layout('navigation_depth')
    checks['progressive_navigation_reduced']=bool(reduced and reduced[-1][0]<reduced[-1][2] and reduced[-1][1]<reduced[-1][3] and reduced[-1][4]==1)
    checks['progressive_idle_full_resolution']=bool(idle and idle[-1][:2]==idle[-1][2:4] and idle[-1][4]==1)
    checks['nonbeauty_full_resolution']=bool(depth and all(v[:2]==v[2:4] and v[4]==0 for v in depth))
    before=sharpness(images['focus_before']);after=sharpness(images['focus_after'])
    focus=cases['focus_after']['focus_distance'];expected=observed.get('focus_hit',{}).get('expected_depth',-100)
    metrics['focus']={'before_sharpness':before,'after_sharpness':after,'actual_distance':focus,'expected_distance':expected}
    checks['focus_click_causality']=bool(observed.get('focus_click_widget') and abs(focus-expected)<1e-3 and after>before*1.3 and rms(roi(images['focus_before']),roi(images['focus_after']))>.01)
    pairs={'wireframe_causal_restore':('wire_off','wire_on','wire_restored'),
      'mixer_light_exposure':('mixer_baseline','mixer_exposure','mixer_exposure_restore'),
      'mixer_light_tint':('mixer_baseline','mixer_tint','mixer_tint_restore'),
      'mixer_light_mute':('mixer_baseline','mixer_mute','mixer_mute_restore'),
      'mixer_light_solo':('mixer_baseline','mixer_solo','mixer_solo_restore'),
      'mixer_group_exposure_tint':('mixer_baseline','mixer_group_values','mixer_group_values_restore'),
      'mixer_group_mute':('mixer_baseline','mixer_group_mute','mixer_group_mute_restore'),
      'mixer_group_solo':('mixer_baseline','mixer_group_solo','mixer_group_solo_restore'),
      'live_cop_causal_restore':('cop_baseline','cop_changed','cop_restored')}
    for name,pair in pairs.items():metrics[name]=causal(images,*pair);checks[name]=metrics[name]['passed']
    checks['wireframe_causal_restore'] &= 'event=viewport_wireframe_composited' in traces['wire_on'] and 'event=viewport_wireframe_composited' not in traces['wire_off']
    badges={}
    for name,aov in (('hud_values','color'),('hud_normal','normal'),('hud_lpe','lpe_direct')):
        badges[name]=match_hud(images[name],hud_batches(traces[name]),lambda b,aov=aov:b['fields'].get('active_aov')==aov)
    metrics['hud']=badges
    checks['hud_live_samples']=bool(badges['hud_values'].get('matched') and badges['hud_values']['fields'].get('sample')=='32' and
        badges['hud_values']['fields'].get('target')=='32' and badges['hud_values']['fields'].get('backend')==device)
    checks['hud_aov_lpe_badge']=bool(all(badges[name].get('matched') for name in ('hud_normal','hud_lpe')) and
        cases['hud_lpe'].get('aov_source')=='lpe:C<RD>L' and any('LPE' in text for text in badges['hud_lpe'].get('lines',{}).values()))
    compilation=match_hud(images['hud_compile'],hud_batches(traces['hud_compile']),lambda b:any(re.search(r'COMPIL|KERNEL|OSL',text) for text in b['lines'].values()))
    metrics['hud_compile']=compilation;checks['hud_compile_status']=compilation['matched']
    fields=badges['hud_values'].get('fields',{});vram=cases['hud_values'].get('vram',{})
    resident=float(fields.get('resident_bytes',0))/1048576;dedicated=float(vram.get('dedicated_mb',0))
    shown=list(badges['hud_values'].get('lines',{}).values())
    source_text=(f'PROCESS GPU RESIDENT {resident:.1f} MIB' in shown)
    if fields.get('allocation_available')=='1':
        source_text &= f"CYCLES GPU ALLOCATION {float(fields.get('allocation_bytes',0))/1048576:.1f} MIB" in shown
        mapped=f"OUT-OF-CORE MAPPED HOST {float(fields.get('mapped_bytes',0))/1048576:.1f} MIB" if fields.get('mapped_available')=='1' else 'OUT-OF-CORE MAPPED HOST UNAVAILABLE'
        source_text &= mapped in shown
    checks['hud_actual_vram']=bool(badges['hud_values'].get('matched') and fields.get('resident_available')=='1' and resident>0 and
       vram.get('available') and abs(resident-dedicated)<max(64,resident*.15) and
       source_text and (device=='CPU' or fields.get('allocation_available')=='1'))
    raw=re.search(r'event=display_driver_inspection_raw_verified source_unchanged=1 native_gpu_available=1 native_gpu_unchanged=1 raw_texture=(\d+) presentation_texture=(\d+)',traces['hud_normal'])
    signed=re.search(r'event=output_driver_selected_aov_range name=normal min=(-?[\d.eE+]+)',traces['hud_normal'])
    checks['raw_aov_preservation']=bool(raw and raw[1]!=raw[2] and signed and float(signed[1])<-.05 and
        'event=display_driver_inspection_raw_verified source_unchanged=1 native_gpu_available=0' in traces['navigation_depth'])
    cop=cases['cop_changed'];basecop=cases['cop_baseline']
    checks['live_cop_causal_restore'] &= (cop.get('cop_category')=='Cop' and cop.get('cop_file')=='op:/obj/cycles_phase2_cop/texture/chk'
       and bool(set(cop.get('cop_cache',{}))-set(basecop.get('cop_cache',{}))) and
       observed.get('cop_source_code_before')==observed.get('cop_source_code_after'))
    light=lambda case,name:cases[case]['authored_lights'][name]
    authored=(light('mixer_exposure','KeyA')['inputs:exposure']==2 and light('mixer_exposure','KeyA')['inputs:intensity']==8
      and light('mixer_mute','KeyA')['inputs:intensity']==0 and light('mixer_solo','Fill')['inputs:intensity']==0
      and all(light('mixer_group_values',key)['inputs:exposure']==1 for key in ('KeyA','KeyB'))
      and all(light('mixer_group_mute',key)['inputs:intensity']==0 for key in ('KeyA','KeyB'))
      and light('mixer_group_solo','Fill')['inputs:intensity']==0)
    panel=observed.get('mixer_widget',{})
    panel_file=Path(panel.get('image',''))
    panel_pixels=read_png(panel_file) if panel_file.is_file() else (0,0,b'')
    panel_visible=(panel_pixels[0]>=300 and panel_pixels[1]>=150 and
                   max(panel_pixels[2],default=0)-min(panel_pixels[2],default=0)>32)
    checks['mixer_authored_usd']=bool(authored and panel.get('visible') is True and panel.get('rows')==3 and
        panel_visible and sha256(panel_file)==panel.get('image_sha256'))
    reopen=rms(roi(images['mixer_baseline']),roi(images['mixer_reopened']))
    metrics['mixer_reopen_rms']=reopen
    checks['mixer_hip_reopen']=reopen<.01 and cases['mixer_baseline']['authored_lights']==cases['mixer_reopened']['authored_lights']
    return {name:bool(value) for name,value in checks.items()},metrics
