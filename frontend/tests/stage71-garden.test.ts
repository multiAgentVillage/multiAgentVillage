import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {sunlight,roomPower,frameAt,phase,campusMinute,bubbleCapacity,speechTier} from '../src/features/workbench/map/garden-time.ts';
import {estimateBubbleBox} from '../src/features/workbench/map/bubble-layout.ts';
import type {SpeechBubbleModel} from '../src/features/workbench/map/types.ts';

test('campus time, seven continuous stages, no double multiplication and cyclic midnight',()=>{
  const clock={start_at:'2026-09-07T06:00',time_multiplier:60};
  assert.equal(campusMinute(clock,60000),420);
  assert.equal(campusMinute(clock,1080000),0);
  assert.equal(campusMinute(undefined,1),720);
  assert.deepEqual([300,390,540,690,840,1020,1140].map(m=>sunlight(m).stage),['黎明','清晨','上午','正午','午后','黄昏','夜晚']);
  for(const t of [0,240,300,345,390,540,690,840,1020,1080,1110,1140,1320,1440]){
    const l=sunlight(t-.0001), r=sunlight(t+.0001);
    assert.ok(Math.abs(l.alpha-r.alpha)<.00001);
    assert.ok(Math.abs(l.power-r.power)<.00001);
    assert.equal(l.tint,r.tint);
    assert.deepEqual(sunlight(t),sunlight(t+1440));
  }
});

test('dorm groups use real sleep flags; empty rooms and active events differ',()=>{
  const id='dorm-undergrad-301',sleep={is_sleeping:true},rest={is_sleeping:false};
  assert.equal(roomPower(id,[],false,1200),0);
  assert.equal(roomPower(id,[sleep],false,1200),0);
  assert.equal(roomPower(id,[rest],false,1200),1);
  assert.equal(roomPower(id,[sleep,rest],false,1200),.32);
  assert.ok(roomPower('auditorium-hall',[],false,1300)<roomPower('auditorium-hall',[],true,1300));
});

test('world frames repeat at a paused cursor and after backward seeks',()=>{
  const frames=(t:number)=>['speaker','student-12','reed','water'].map(k=>frameAt(t,4,3,phase(k)));
  const before=frames(1250);
  assert.notDeepEqual(before,frames(1890));
  assert.deepEqual(before,frames(1250));
  assert.ok(new Set(before).size>1);
});
test('viewport density and zoom summaries preserve source data',()=>{
  assert.equal(bubbleCapacity(1440,900,1.55),8);
  assert.ok(bubbleCapacity(400,460,1.55)<6);
  assert.equal(bubbleCapacity(1280,720,.35),7);
  const source={speakerName:'同学',text:'讲座进行中。'.repeat(10)} as SpeechBubbleModel;
  const overviewPrivate=speechTier(source,.3);
  assert.equal(overviewPrivate.text,'•••');
  assert.equal(overviewPrivate.compactIcon,true);
  assert.equal(overviewPrivate.fullText,source.text);
  const miniBox=estimateBubbleBox(overviewPrivate.text,overviewPrivate.speakerName,1440,{compactIcon:overviewPrivate.compactIcon});
  assert.ok(miniBox.width>=54 && miniBox.width<=68 && miniBox.height<=30, `Overview private bubble must fit three dots compactly, got ${miniBox.width}x${miniBox.height}`);
  assert.equal(speechTier(source,1.55).text,source.text);
  assert.equal(speechTier(source,1.55).compactIcon,false);
  assert.equal(speechTier(source,.85).text.length,28);
  const overviewPublic=speechTier({...source,isPublic:true,speakerName:'【公开】同学'},.4);
  assert.equal(overviewPublic.text.length,11);
  assert.equal(overviewPublic.compactIcon,false);
});
const file='public/skins/hana/skin.json';
test('local v5 anchors cover every real furniture slot, indoor region and character', {skip:!fs.existsSync(file)},()=>{
  const data=JSON.parse(fs.readFileSync(file,'utf8'));
  assert.equal(data.version,5);
  const map=data.maps['tsinghua-grid-v1'];
  const original=JSON.parse(fs.readFileSync('../backend/app/assets/maps/tsinghua-grid-v1/manifest.json','utf8'));
  const counts:Record<string,number>={};
  for(const s of original.spots)for(const slot of s.slots){
    if(!['bed','sofa','chair','auditorium_seat','bench'].includes(slot.kind))continue;
    const item=map.poses[slot.x+','+slot.y];
    assert.equal(item.location,s.location_id);assert.equal(item.kind,slot.kind);assert.equal(item.facing,slot.facing);
    counts[item.kind]=(counts[item.kind]??0)+1;
    if(item.kind==='bed'){
      const [x,y]=item.head;
      assert.equal(Math.abs(x)+Math.abs(y),1);
      assert.ok(original.collision_grid[slot.y+y][slot.x+x]);
      assert.ok(Array.isArray(item.sleep) && item.sleep.length===2, `Missing sleep anchor for bed ${slot.x},${slot.y}`);
      assert.ok(Array.isArray(item.bedBox) && item.bedBox.length===4);
      assert.ok(Array.isArray(item.sleepBox) && item.sleepBox.length===4);
      const [sx,sy]=item.sleep;
      const [bl,bt,br,bb]=item.bedBox;
      assert.ok(sx>bl && sx<br && sy>bt && sy<bb, `Sleep anchor outside bed box at ${slot.x},${slot.y}`);
    }
  }
  assert.deepEqual(counts,{bed:18,chair:76,auditorium_seat:12,sofa:11,bench:12});
  assert.equal(Object.keys(map.idle).length,26);
  assert.equal(Object.keys(map.lighting.rooms).length,19);
  for(const [id,runs] of Object.entries(map.lighting.rooms) as [string,number[][]][]){
    for(const [x,y,w] of runs)for(let i=0;i<w;i+=32)assert.equal(original.arena_grid[y/32][(x+i)/32],id);
  }
  assert.deepEqual(Object.keys(map.lighting.masks),Object.keys(map.lighting.rooms));
  assert.equal(map.lighting.posts.length,9);
  const posts: [number,number][] = map.lighting.posts;
  assert.ok(posts.some(([x])=>x<10*32) && posts.some(([x])=>x>70*32));
  for(const [i,[px,py]] of posts.entries()){
    for(const [qx,qy] of posts.slice(0,i)){
      assert.ok(Math.hypot(px-qx,py-qy)>=12*32, 'Keep at least twelve tiles between streetlights');
    }
    assert.deepEqual([px%32,py%32],[16,16]);
    const x=Math.floor(px/32), y=Math.floor(py/32);
    assert.equal(original.collision_grid[y][x],0);
    assert.equal(map.poses[x+','+y],undefined);
  }
  for(const asset of [map.pose_url,map.ambient,map.still,map.still_fg,map.pond,map.lighting.url])assert.ok(fs.existsSync('public'+asset));
});
