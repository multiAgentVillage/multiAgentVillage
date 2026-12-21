// Synthetic fixture. Built separately, never imported by the application.
import React, { useState } from 'react';
import {createRoot} from 'react-dom/client';
import { QueryClientProvider, QueryClient } from '@tanstack/react-query';
import {CampusMap} from '../src/features/workbench/CampusMap';
import '@fontsource/fusion-pixel-10px-proportional-sc';
import '../src/styles/global.css';
import '../src/styles/garden.css';
import campus from '../../backend/app/assets/maps/tsinghua-grid-v1/manifest.json';
import town from '../../backend/app/assets/maps/campus-grid-v1/manifest.json';

const query = new URLSearchParams(location.search);
const scene = query.get('scene') || 'day';
const map = scene === 'town' ? town : campus;
const target = {hall:'auditorium-seats',pond:'lotus-pavilion',night:'dorm-301-beds'}[scene] || query.get('spot');
const spots = target ? map.spots.filter(s=>s.location_id===target) : map.spots;
const slots = spots.flatMap(s=>(s.slots?.length?s.slots:[s.tile]).map(t=>({s,t})));
const agents = Array.from({length:scene==='town'?25:17},(_,i)=>{
 const {s,t} = slots[(target?i:i*13)%slots.length];
 return {agent_id:'a'+i, name:'同学'+(i+1),sprite_key:'student-'+String(i+1),
  location_id:s.location_id, position:{x:t.x*32+16,y:t.y*32+16},is_sleeping:scene==='night'&&i%4!==0,
  arena_id:s.arena_id,activity_role:scene==='hall'?(i?'participant':'host'):null};
});
const run={run_id:'visual',map_id:map.map_id,agents,status:'RUNNING',sim_time_ms:0,sim_speed:1,activities:[],
 campus_clock:{start_at:'2026-09-07T'+(scene==='night'?'23':scene==='dusk'?'18':'10')+':00',time_multiplier:60},
 locations:map.spots.map(s=>({...s,is_open:true,notes:[]}))};
const events = scene==='hall'?Array.from({length:90},(_,i)=>({event_id:'e'+i,seq:i+1,type:'MessageDelivered',sim_time_ms:i*1000,payload:{from_agent_id:'a'+(i%12),to_agent_id:'a'+((i+1)%12),message:'欢迎来大礼堂，一起听讲。'}})):[];
const drive={playing:true,speed:1,durationMs:1440000,targetTimeMs:0,seekVersion:1,projectAt:timeMs=>({timeMs,run:{...run,sim_time_ms:timeMs},events:[],seq:0}),onTick:()=>{}};
function Fixture(){
 const [key,set]=useState(0);
 const [sample,select]=useState();
 const [connected,link]=useState(true);
 window.online=link;
 window.home=()=>{sync(run);select(undefined);link(true)};
 window.replayAt=(ms)=>select({...drive,playing:false,targetTimeMs:ms,seekVersion:ms+1});
 window.details=(ms,location,playing=false)=>{
   const s=map.spots.find(s=>s.location_id===location);
   const persons=s.slots.map((t,i)=>({...agents[i%agents.length],agent_id:'p'+i,
     arena_id:s.arena_id,location_id:location,is_sleeping:t.kind==='bed',
     position:{x:t.x*32+16,y:t.y*32+16}}));
   sync({...run,agents:persons,status:playing?'RUNNING':'PAUSED',sim_time_ms:ms});
 };
 const [state,sync]=useState(run);
 window.remount=()=>set(v=>v+1);
 window.freeze=ms=>sync({...run,status:'PAUSED',sim_time_ms:ms});
 return <CampusMap key={key} run={state} offline={{map,controls:null}} events={events} connected={connected} onSelect={()=>{}} replayDrive={scene==='replay'?drive:sample}/>;
}
createRoot(document.getElementById('root')).render(<QueryClientProvider client={new QueryClient()}><Fixture/></QueryClientProvider>);
