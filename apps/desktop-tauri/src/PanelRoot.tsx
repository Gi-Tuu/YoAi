import { todayCards } from "./app/TodayWindows";
import { CommsPage } from "./components/CommsPage";
import { DeliveryContext } from "./components/FileChanges";
import { QueueContext } from "./components/Queue";
import { queueFromPanel, revertFromPanel } from "./lib/panels";
import { panelId } from "./lib/panels";
import { ToolDock } from "./components/ToolDock";
import { DesktopPanel, usePanelPacket } from "./components/DesktopPanel";

export function PanelRoot() {
  const props = usePanelPacket();
  if (panelId.startsWith("today-")) return <DesktopPanel card={todayCards(props).find(c => c.id === panelId)!} />;
  if (panelId.startsWith("comm-")) return <CommsPage />;
  return (
    <QueueContext.Provider value={props.queue ? { ...props.queue, act: queueFromPanel } : null}>
      <DeliveryContext.Provider value={{ view: props.delivery ?? null, revert: revertFromPanel }}>
        <ToolDock {...props} />
      </DeliveryContext.Provider>
    </QueueContext.Provider>
  );
}
