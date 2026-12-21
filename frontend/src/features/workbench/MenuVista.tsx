import { resolveMapSkinConfig } from './map/asset-registry';

export function MenuVista() {
  const skin=resolveMapSkinConfig('tsinghua-grid-v1');
  if(!skin) return <div className="vista-fallback" />;
  return <div className="vista" aria-hidden>
    {skin.water_tiles.map(([x,y])=><i key={x+'-'+y} style={{left:x/84*100+'%',top:y/56*100+'%',
      backgroundImage:'url('+skin.water_frames_url+')'}} />)}
    <img src={skin.still??skin.base_url} alt="" />
    {skin.waterfall_frames_url && skin.waterfall_tile && <i className="falls" style={{
      left:skin.waterfall_tile[0]/84*100+'%',top:skin.waterfall_tile[1]/56*100+'%',
      backgroundImage:'url('+skin.waterfall_frames_url+')'}} />}
    {skin.landmarks?.map(l=><div key={l.id} style={{position:'absolute',left:l.tile_x/84*100+'%',top:l.tile_y/56*100+'%',
      width:l.width_tiles/84*100+'%',height:l.height_tiles/56*100+'%'}}>
      <img src={l.base_url} alt=""/>{l.foreground_url&&<img src={l.foreground_url} alt=""/>}
    </div>)}
    {skin.foreground_url&&<img src={skin.still_fg??skin.foreground_url} alt=""/>}
    {Array.from({length:18},(_,i)=><b key={i} style={{left:(i*37%94)+'%',animationDelay:-i*2.3+'s'}} />)}
  </div>
}
