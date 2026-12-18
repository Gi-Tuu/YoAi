import { BoundaryPage } from "./BoundaryPage";
import { UsagePage } from "./UsagePage";
import { McpPage } from "./McpPage";
import { SkillPage } from "./SkillPage";
import { MetaPage } from "./MetaPage";
import { ModelConfigPage } from "./ModelConfigPage";
import type { Shortcut } from "../lib/sidebar";

export function ManagementPage({id,onSession}:{id:Shortcut;onSession:(id:string)=>void}){
  switch(id){
    case "usage":return <UsagePage onOpenSession={onSession}/>;
    case "model":return <ModelConfigPage/>;
    case "meta":return <MetaPage/>;
    case "mcp":return <McpPage/>;
    case "skill":return <SkillPage/>;
    case "boundary":return <BoundaryPage/>;
  }
}
