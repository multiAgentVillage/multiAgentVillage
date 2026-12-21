import type Phaser from 'phaser';
import type {RunState} from '../../../api/simulation';
import type {ExternalMapSkinConfig} from './asset-registry';
import type {ResolvedAgentPose} from './types';
import {campusMinute, sunlight, roomPower, frameAt,phase} from './garden-time.ts';

/** World-space quarter-resolution light map. Only refresh the texture when the lighting changes. */
export class GardenScene {
  private readonly layer:Phaser.Textures.CanvasTexture;
  private readonly shadows:Phaser.GameObjects.Graphics;
  private readonly ripples: Phaser.GameObjects.Graphics;
  private readonly lamps = new Map<string,[number,number,number][]>();
  private readonly motes:Phaser.GameObjects.Graphics;
  private readonly ambient: {sprite:Phaser.GameObjects.Image; count:number; offset:number; speed:number; delay:number}[]=[];
  private readonly maskAtlas?: HTMLImageElement;
  private readonly reduced=window.matchMedia('(prefers-reduced-motion: reduce)');
  private signature='';
  private power=0;
  private slow=0;
  private lastFrame=-1;
  private lastTime=-1;

  private readonly scene: Phaser.Scene;
  private readonly cfg: ExternalMapSkinConfig;
  constructor(scene:Phaser.Scene,cfg:ExternalMapSkinConfig,width:number,height:number){
    this.scene=scene;
    this.cfg=cfg;
    this.layer=scene.textures.createCanvas('garden-sky',width/4,height/4)!;
    scene.add.image(0,0,'garden-sky').setScale(4).setOrigin(0).setDepth(5000);
    this.shadows=scene.add.graphics().setDepth(18);
    this.ripples=scene.add.graphics().setDepth(17);
    this.motes=scene.add.graphics().setDepth(5100);
    if(scene.textures.exists('garden-ambient')){
      for(const obj of cfg.sceneObjects??[]){
        const sprite=scene.add.image(obj.x,obj.y,'garden-ambient',obj.offset).setOrigin(0).setDepth(obj.depth);
        this.ambient.push({sprite,offset:obj.offset,count:obj.count,
          speed:obj.kind==='fireplace_lit'?7:obj.kind.startsWith('grandfather')?4:obj.kind==='crown'?1.1:2,
          delay:phase(obj.kind+obj.x+','+obj.y)});
      }
    }
    if(scene.textures.exists('garden-light-masks')){
      this.maskAtlas=scene.textures.get('garden-light-masks').getSourceImage() as HTMLImageElement;
    }
    for(const [x,y] of cfg.lighting?.posts??[]) this.buildLamp(x,y);
    // Window anchors are generally above the first floor tile.
    for(const [x,y,r] of cfg.lighting?.lights??[]){
      const room=Object.entries(cfg.lighting!.rooms).find(([,runs])=>
        runs.some(([left,top,w,h])=>x>=left && x<left+w && y>=top-56 && y<top+h));
      if(room){
        const list=this.lamps.get(room[0])??[];
        list.push([x,y,r]);
        this.lamps.set(room[0],list);
      }
    }
  }

  private buildLamp(x:number,y:number){
    const post=this.scene.add.graphics().setPosition(x,y).setDepth(100+y);
    // Coordinates are in native 2px units, referenced from the iron foot.
    const rect=(c:number,left:number,top:number,w:number,h:number)=>
      post.fillStyle(c).fillRect(left*2,top*2,w*2,h*2);
    // Warm limestone grey with a lighter sunlit edge.
    const rim=0x78766e, stone=0xaaa79b, glint=0xcac6b8, trim=0x928f84;
    post.fillStyle(0x675849,.17).fillEllipse(2,0,24,7);
    rect(rim,-2,-21,4,20);
    rect(stone,-2,-20,3,17);
    rect(glint,-1,-19,1,16);
    rect(rim,-4,-3,8,3);
    rect(stone,-3,-3,6,2);
    rect(glint,-3,-3,4,1);
    rect(trim,-2,-6,4,1);
    rect(rim,-5,-31,10,11);
    rect(trim,-4,-30,8,9);
    rect(0xffe3a6,-3,-29,6,7);
    rect(0xfff1ce,-2,-29,2,6);
    rect(rim,-7,-32,14,2);
    rect(stone,-6,-32,12,1);
    rect(stone,-5,-34,10,2);
    rect(glint,-4,-34,5,1);
    rect(rim,-3,-35,6,1);
    rect(trim,-1,-37,2,2);
    rect(trim,-3,-20,6,1);
  }

  draw(run:RunState,poses:ResolvedAgentPose[],ms:number,delta:number){
    const cam=this.scene.cameras.main;
    const lighting=this.cfg.lighting!;
    const reduced=this.reduced.matches;
    this.slow=Math.min(180,Math.max(0,this.slow+(delta>35?2:-1)));
    const sparse=this.slow>30;
    const constrained=this.slow>65;
    const cached=this.slow>120;
    const t=reduced?0:ms;
    for(const a of this.ambient){
      const bounds=cam.worldView;
      if(constrained && (a.sprite.x+128<bounds.left || a.sprite.y+128<bounds.top ||
        a.sprite.x>bounds.right || a.sprite.y>bounds.bottom))continue;
      const frame=a.offset+frameAt(t,a.count,a.speed,a.delay);
      if(Number(a.sprite.frame.name)!==frame)a.sprite.setFrame(frame);
    }
    const minute=campusMinute(run.campus_clock,ms);
    const lightMinute=Math.floor(minute*(cached?1:4))/(cached?1:4);
    const key=[lightMinute,...run.agents.map(a=>[a.arena_id,a.is_sleeping,a.activity_id,a.is_sleeping?'':Math.floor((a.position?.x??0)/32),Math.floor((a.position?.y??0)/32)].join(':')),
      ...(run.activities??[]).map(a=>a.status)].join('|');
    if(key!==this.signature){
      this.signature=key;
      const sun=sunlight(lightMinute);
      this.power=sun.power;
      const ctx=this.layer.context;
      ctx.setTransform(.25,0,0,.25,0,0);
      const {width,height}=this.layer.canvas;
      ctx.clearRect(0,0,width*4,height*4);
      ctx.fillStyle='rgba('+sun.tint+','+sun.alpha+')';
      ctx.fillRect(0,0,width*4,height*4);
      const glow=(x:number,y:number,r:number,intensity:number)=>{
        const g=ctx.createRadialGradient(x,y,1,x,y,r);
        g.addColorStop(0,'rgba(255,222,133,'+intensity+')');
        g.addColorStop(.37,'rgba(255,192,87,'+intensity*.6+')');
        g.addColorStop(1,'rgba(255,177,66,0)');
        ctx.fillStyle=g;ctx.fillRect(x-r,y-r,r*2,r*2);
      };
      for(const [id,mask] of Object.entries(lighting.masks??{})){
        if(!this.maskAtlas) break;
        const people=run.agents.filter(a=>a.arena_id===id);
        const active=(run.activities??[]).some(a=>a.status==='active'&&run.locations.some(l=>l.location_id===a.location_id&&l.arena_id===id));
        const level=roomPower(id,people,active,minute);
        if(!level)continue;
        const [left,top,sy,w,h]=mask;
        const scatter=()=>ctx.drawImage(this.maskAtlas!,0,sy,w,h,left,top,w*4,h*4);
        ctx.save();
        ctx.globalCompositeOperation='destination-out';
        ctx.globalAlpha=.81*level;
        scatter();
        ctx.globalCompositeOperation='source-over';
        ctx.globalAlpha=level*(.016+.11*sun.power);
        scatter();
        ctx.restore();
        if(sun.power>.01){
          for(const [x,y,r] of this.lamps.get(id)??[])glow(x,y,r*1.6,level*.29*sun.power);
          if(level===.32)for(const agent of people){
            if(agent.is_sleeping)continue;
            const pos=agent.position??poses.find(p=>p.agentId===agent.agent_id);
            if(pos)glow(pos.x,pos.y-14,73,sun.power*.18);
          }
        }
      }
      if(sun.power>.01)for(const [x,y] of lighting.posts??[]){
        ctx.save();
        ctx.translate(x,y);
        ctx.scale(1,.56);
        glow(0,0,100,.26*sun.power);
        ctx.restore();
        glow(x,y-51,49,.37*sun.power);
        glow(x,y-51,14,.87*sun.power);
      }
      this.layer.refresh();
      this.shadows.clear();
      this.shadows.fillStyle(0x372c26,.16*(1-sun.power));
      for(const [x,y] of lighting.trees){
        this.shadows.fillEllipse(x*32+16-26*sun.shadow,y*32+25,42+32*Math.abs(sun.shadow),14);
      }
      for(const lm of this.cfg.landmarks??[]){
        const cx=(lm.tile_x+lm.width_tiles/2)*32, base=(lm.tile_y+lm.height_tiles-.4)*32;
        this.shadows.fillEllipse(cx-18*sun.shadow,base,lm.width_tiles*24,15+Math.abs(sun.shadow)*12);
      }
      this.scene.game.canvas.dataset.sky=sun.stage;
    }
    if(this.lastTime===ms)return;
    this.lastTime=ms;
    const interval=cached?160:65;
    const frame=Math.floor(t/interval)*interval;
    if(frame===this.lastFrame)return;
    this.lastFrame=frame;
    const fx=this.motes.clear();
    this.ripples.clear();
    if(reduced)return;
    const seconds=frame/1000;
    const waterFx=this.ripples;
    if(this.cfg.waterfall_tile){
      const [x,y]=this.cfg.waterfall_tile;
      for(let i=0;i<(sparse?4:10);i++){
        const age=(seconds*1.8+i*.23)%1;
        waterFx.fillStyle(0xe2fffb,Math.sin(age*Math.PI)*.83);
        waterFx.fillRect(x*32+4+(19*i)%55,y*32+111-13*Math.sin(age*Math.PI),4,3);
      }
    }
    lighting.trees.forEach(([x,y],i)=>{
      if(sparse&&i%2)return;
      const life=(seconds/8+i*.217)%1;
      fx.fillStyle(0xeebc53,Math.sin(life*Math.PI)*.86);
      fx.fillRect(Math.round(x*32+16+19*Math.sin(life*6+i)),Math.round(y*32-55+life*95),6,4);
    });
    const water=this.cfg.water_tiles;
    for(let i=0;i<(sparse?8:20)&&water.length;i++){
      const [x,y]=water[(i*37+19)%water.length];
      const pulse=.5+.5*Math.sin(seconds*2+i*42);
      waterFx.fillStyle(0xffedb8,.35*pulse);
      waterFx.fillRect(x*32+6,y*32+19,Math.round(5+12*pulse),2);
      if(this.power>.2){
        if (x<8 || x>22 || y<21 || y>34) continue;
        fx.fillStyle(0xffec89,pulse*this.power);
        fx.fillRect(x*32+9+9*Math.sin(i+seconds),y*32+8*Math.cos(i+seconds*.55),4,4);
      }
    }
  }
}
