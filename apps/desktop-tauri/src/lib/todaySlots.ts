// Finite native window labels. Persist only the reference, never task text or approvals.
export const todayIds=Array.from({length:8},(_,i)=>"today-"+(i+1));
export type TodayKind="goals"|"knowledge"|"business"|"schedule";
export type Subject={kind:TodayKind;key:string};
const slots=new Map<string,Subject|undefined>();
export function readSubject(id:string):Subject|undefined{
  if(!todayIds.includes(id))return;
  if(slots.has(id))return slots.get(id);
  try{
    const value=JSON.parse(localStorage.getItem("yoai.subject."+id)??"null");
    if(value&&["goals","knowledge","schedule","business"].includes(value.kind)&&typeof value.key==="string"){slots.set(id,value);return value}
  }catch{/* use the current session */}
  slots.set(id,undefined);
  return undefined;
}
export function chooseSlot({kind,key}:Subject,used:string[]){
  const same=todayIds.find(id=>{
    const prev=readSubject(id);
    return prev?.kind===kind&&prev.key===key;
  });
  const id=same??todayIds.find(i=>!used.includes(i)&&!readSubject(i))??todayIds.find(i=>!used.includes(i));
  if(!id)return;
  if(!same){
    slots.set(id,{kind,key});
    try{localStorage.setItem("yoai.subject."+id,JSON.stringify({kind,key}))}catch{/* use the current session */}
  }
  return id;
}
