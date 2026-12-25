import {useSyncExternalStore} from "react";
import {invoke} from "@tauri-apps/api/core";

const preference="yoai.extension.notes";
const changed="yoai:notes-preference";

export function notesEnabled(){
  try{
    const choice=localStorage.getItem(preference);
    if(choice!==null)return choice==="on";
    // Infer previous use only from the tool's own layout metadata.
    return !!localStorage.getItem("yoai.panel.geometry.wb-notes")||
      ["yoai.panels.open","yoai.workspace.v1","yoai.workspace.saved","yoai.toolbox.pins"]
        .some(key=>localStorage.getItem(key)?.includes('"wb-notes"')===true);
  }catch{return false}
}

function subscribe(refresh:()=>void){
  const sync=(event:StorageEvent)=>{if(!event.key||event.key===preference)refresh()};
  window.addEventListener("storage",sync);
  window.addEventListener(changed,refresh);
  return ()=>{window.removeEventListener("storage",sync);window.removeEventListener(changed,refresh)};
}

export function useNotesEnabled(){
  return useSyncExternalStore(subscribe,notesEnabled);
}

export async function setNotesEnabled(enabled:boolean){
  const old=notesEnabled();
  localStorage.setItem(preference,enabled?"on":"off");
  try{
    if("__TAURI_INTERNALS__" in window)await invoke("notes_extension",{enabled});
  }catch(error){
    localStorage.setItem(preference,old?"on":"off");
    throw error;
  }finally{window.dispatchEvent(new Event(changed))}
}

export async function migrateNotes(){
  await setNotesEnabled(notesEnabled());
}
