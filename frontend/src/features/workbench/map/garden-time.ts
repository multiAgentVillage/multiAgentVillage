import type {CampusClock, AgentSummary} from '../../../api/simulation.ts';
import type {SpeechBubbleModel} from './types.ts';

// Campus minutes, sky RGB, overlay opacity, outdoor lamp power. Match both midnight endpoints.
const sky=[
  [0,22,35,79,.54,1],[240,20,34,72,.58,1],[300,46,56,109,.48,.9],
  [345,181,125,132,.29,.45],[390,255,183,116,.17,.08],[540,255,229,170,.055,0],
  [690,255,245,201,.02,0],[840,255,239,181,.055,0],[1020,255,191,104,.15,.04],
  [1080,255,143,74,.26,.38],[1110,115,93,151,.32,.72],[1140,47,64,124,.42,.9],
  [1320,28,43,91,.50,1],[1440,22,35,79,.54,1],
];

export function campusMinute(clock:CampusClock|undefined|null,ms:number){
  if(!clock || !Number.isFinite(ms))return 720;
  const base=Date.parse(clock.start_at+':00Z');
  if(!Number.isFinite(base))return 720;
  return ((base+Math.floor(ms*clock.time_multiplier))%86400000+86400000)%86400000/60000;
}
export function sunlight(minute:number){
  const safeMinute=Number.isFinite(minute)?minute:720;
  const t=((safeMinute%1440)+1440)%1440;
  const end=sky.findIndex(row=>row[0]>t);
  const idx=end>0?end:sky.length-1;
  const a=sky[idx-1],b=sky[idx];
  const fraction=(t-a[0])/(b[0]-a[0]);
  const blend=fraction*fraction*(3-2*fraction);
  const value=(i:number)=>a[i]+(b[i]-a[i])*blend;
  const stageIdx=[390,540,690,840,1020,1140,1440].findIndex(bound=>t<bound);
  const stage=['黎明','清晨','上午','正午','午后','黄昏','夜晚'][stageIdx>=0?stageIdx:6];
  return {stage:t<300?'夜晚':stage, tint:[1,2,3].map(i=>Math.round(value(i))).join(','),
    alpha:value(4), power:value(5),shadow:Math.sin((t-720)*Math.PI/720)};
}
export function roomPower(room:string, people:Pick<AgentSummary,'is_sleeping'>[],active:boolean,minute:number){
  const awake=people.filter(p=>!p.is_sleeping).length;
  if(room.startsWith('dorm-')||room.startsWith('zhaolan-prof-')){
    return awake===0?0:awake===people.length?1:.32;
  }
  if(active)return 1;
  if(people.length)return .85;
  return minute>=(room.includes('dining')?330:420)&&minute<(room.includes('library')?1350:1260)?.5:.13;
}
export function phase(key:string){
  let n=0;
  for(const c of key)n=(31*n+c.charCodeAt(0))>>>0;
  return n%7907;
}
export function frameAt(ms:number,count:number,fps:number,offset=0){
  return Math.floor((ms+offset)*fps/1000)%count;
}
export function speechTier(b:SpeechBubbleModel,zoom:number){
  const isPublic=Boolean(b.isPublic);
  const n=zoom<.69?(isPublic?10:0):zoom<1.05?27:160;
  const chars=Array.from(b.text);
  return {
    ...b,
    fullText:b.fullText??b.text,
    compactIcon:n===0,
    text:n===0?'•••':chars.length>n?chars.slice(0,n).join('')+'…':b.text,
  };
}
export function bubbleCapacity(width:number,height:number,zoom:number){
  return Math.min(8,Math.max(1,Math.floor(width*height/(zoom<.69?124000:156000))));
}
