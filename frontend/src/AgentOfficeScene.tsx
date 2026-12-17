import {useEffect, useRef} from "react";

export type OfficePose = "type" | "check" | "file" | "rest";

// A small, local pixel scene. Only the actor and workstation move with the job.
function paint(ctx:CanvasRenderingContext2D, pose:OfficePose, frame:number) {
  const rect=(x:number,y:number,w:number,h:number,color:string)=>{
    ctx.fillStyle=color; ctx.fillRect(Math.round(x),Math.round(y),w,h);
  };
  const navy="#1c3154", blue="#456ca2", light="#f8dea0", ink="#25374d";
  const line=(x:number,y:number,w:number,color:string)=>rect(x,y,w,1,color);
  ctx.clearRect(0,0,216,80);
  rect(0,0,216,80,"#e2eaf5"); rect(0,50,216,3,"#bbcbe0"); rect(0,53,216,27,"#cbd7e7");
  for(let i=0;i<4;i++){line(0,60+i*6,216,"#c1cfdf");for(let x=i%2*16;x<216;x+=40)rect(x,61+i*6,1,4,"#c1cfdf");}
  // A mullioned window, skyline, framed print and two archive shelves.
  rect(10,7,64,33,"#95aac4");rect(12,9,60,27,"#a3bedc");rect(14,10,56,10,"#bbd2e7");
  rect(58,12,5,5,"#ffdb88");
  for(let i=0;i<8;i++){const h=[6,10,8,15,6,11,9,14][i];rect(13+i*7,36-h,6,h,"#83a0bf");}
  rect(40,9,2,28,"#edf3f7");rect(12,23,60,2,"#edf3f7");rect(8,38,68,3,"#738ba5");
  rect(91,9,15,18,blue);rect(93,11,11,14,"#fff7da");rect(95,17,3,6,"#efb853");rect(99,14,3,9,"#5175a8");
  rect(159,13,43,3,navy);rect(160,35,42,3,navy);
  for(let i=0;i<5;i++){rect(162+i*5,4+i%2,4,9-i%2,i%2?blue:"#ecbd6c");rect(163+i*5,8,2,1,"#f4ebce");}
  for(let i=0;i<3;i++){rect(161+i*13,25,12,10,["#91a9c7","#c59468","#8c9eb7"][i]);rect(164+i*13,28,6,2,"#f5ebd6");}
  // Workbench with CRT and glowing lines of type.
  rect(26,46,68,4,"#9e745b");rect(25,45,70,2,"#d7ac7d");rect(29,50,4,17,navy);rect(87,50,4,17,navy);
  rect(33,28,23,15,navy);rect(35,30,19,10,"#456fa5");rect(38,32,8,1,"#dbe9ed");
  rect(38,35,pose==="type"?4+(frame%4)*2:8,1,light);rect(42,42,5,3,navy);
  rect(56,43,13,2,"#526a86");rect(29,41,3,4,"#e8c36c");
  // Amber lamp, office archive cart, house plant.
  rect(82,32,2,13,blue);rect(78,30,9,4,"#ecbb5f");rect(80,28,5,2,"#ecbb5f");
  rect(161,48,36,18,"#839ab8");rect(159,46,40,3,navy);
  for(let i=0;i<2;i++){rect(164+i*16,51,13,11,"#c4d1e1");rect(168+i*16,53,6,2,blue);}
  rect(162,66,3,3,ink);rect(193,66,3,3,ink);
  rect(202,54,9,8,"#c18e69");rect(205,39,2,15,"#526c76");rect(200,41,5,4,"#728d8e");rect(207,45,5,4,"#637f82");rect(204,36,4,5,"#839b97");
  const moving=pose==="check",typing=pose==="type",filing=pose==="file";
  const step=moving?frame%24:0;
  const x=typing?69:filing?151:moving?93+Math.min(step,24-step)*3:110;
  const bob=(moving||typing)&&frame%4===1?1:0, y=43+bob;
  rect(x-6,69,19,2,"#a9b9cd");
  if(typing){rect(x+10,52,3,11,blue);rect(x+1,60,12,3,blue);rect(x+6,63,2,5,navy);rect(x+2,68,12,2,navy);}
  // Dark curls, round glasses, rolled sleeves, gold messenger satchel.
  rect(x+1,y-7,10,2,ink);rect(x-1,y-5,14,7,ink);rect(x+1,y,10,8,"#d99f77");
  rect(x,y+2,10,2,navy);rect(x,y+2,3,3,"#afcee4");rect(x+5,y+2,3,3,"#afcee4");rect(x+10,y+2,3,3,"#dfa77f");
  rect(x+3,y+8,6,2,"#c3896c");rect(x,y+10,11,9,blue);rect(x+1,y+10,2,8,"#88a5cc");rect(x+7,y+11,2,4,light);
  if(typing){const hand=frame%2;rect(x-3,y+11,5,3,blue);rect(x-8,y+8+hand,6,3,"#e5b48d");rect(x-4,y+17,14,4,navy);rect(x-4,y+20,4,5,navy);rect(x-7,y+24,7,2,ink);}
  else{const stride=moving&&frame%2?3:0;rect(x+1-stride,y+19,4,7,navy);rect(x+7+stride,y+19,4,7,navy);rect(x-stride,y+25,6,2,ink);rect(x+6+stride,y+25,6,2,ink);
    rect(x+10,y+11,4,5,blue);rect(x+12,y+13,3,4,"#e5b48d");
    if(moving||filing){rect(x+10,y+14,9,7,"#deb356");rect(x+11,y+13,4,2,light);line(x+12,y+17,5,"#f9e0a6");}}
}
export default function AgentOfficeScene({pose}:{pose:OfficePose}){
  const canvas=useRef<HTMLCanvasElement>(null);
  useEffect(()=>{
    const ctx=canvas.current?.getContext("2d");if(!ctx)return;
    const reduced=window.matchMedia("(prefers-reduced-motion: reduce)");
    let timer:number|undefined,frame=0;
    const sync=()=>{window.clearInterval(timer);paint(ctx,pose,0);
      if(pose!=="rest"&&!reduced.matches&&!document.hidden)timer=window.setInterval(()=>paint(ctx,pose,++frame),175);
    };
    sync();reduced.addEventListener("change",sync);document.addEventListener("visibilitychange",sync);
    return ()=>{window.clearInterval(timer);reduced.removeEventListener("change",sync);document.removeEventListener("visibilitychange",sync);};
  },[pose]);
  return <canvas aria-hidden="true" ref={canvas} width={216} height={80} className="office-scene"/>;
}
