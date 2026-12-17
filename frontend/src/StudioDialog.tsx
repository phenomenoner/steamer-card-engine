import {useEffect, useId, useRef, type ReactNode} from "react";
import Icon from "./StudioIcon";
export default function StudioDialog({title, children, close}:{title:string;children:ReactNode;close:()=>void}) {
  const ref=useRef<HTMLDialogElement>(null);
  const titleId=useId();
  useEffect(()=>{const dialog=ref.current!; const opener=document.activeElement; dialog.showModal(); return ()=>{dialog.close(); if(opener instanceof HTMLElement && opener.isConnected) opener.focus();};},[]);
  return <dialog ref={ref} className="studio-dialog" aria-labelledby={titleId} onCancel={e=>{e.preventDefault();close()}} onClick={e=>{if(e.target===ref.current){const r=ref.current.getBoundingClientRect(); if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom) close()}}}>
    <header><h2 id={titleId}>{title}</h2><button type="button" className="icon-button" onClick={close} aria-label="關閉視窗"><Icon name="x"/></button></header><div className="studio-dialog-body">{children}</div>
  </dialog>;
}
