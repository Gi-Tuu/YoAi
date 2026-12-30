/** IPC 客户端：封装 Tauri 命令，维护去重与事件订阅。
 *  后台接收与前台渲染分离：所有消息先进队列，按帧批量 flush 给订阅者。 */

import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import type { BusinessTaskDraft, BusinessTemplate, BusinessTrigger, ChannelConfigPatch, ChatAgentPayload, ChatTaskCreatePayload, Command, ComputerPolicy, RuntimeMsg, ScheduleJobDraft, SearchConfigPatch, TaskBudgetPolicy } from "../types/ipc";
import { PROTOCOL_VERSION } from "../types/ipc";

type Listener = (msg: RuntimeMsg) => void;

export class IpcClient {
  private listeners = new Set<Listener>();
  private seen = new Set<string>();        // task_id:run_id:seq 去重
  private drafts = new Map<string, { round: number; seq: number; text: string }>();
  private queue: RuntimeMsg[] = [];
  private flushScheduled = false;
  private unlisten: (() => void) | null = null;
  private unlistenBatch: (() => void) | null = null;
  connected = false;

  /** 订阅 Tauri 发出的 runtime 消息。 */
  async connect(): Promise<void> {
    if (this.unlisten) return;
    // Rust 微批通道：payload 为 RuntimeMsg 数组时逐条按序入队；单对象负载忽略，避免测试广播时重复消费
    this.unlistenBatch = await listen<RuntimeMsg[]>("runtime://message-batch", (e) => {
      const payload: unknown = e.payload;
      if (!Array.isArray(payload)) return;
      for (const m of payload) this.enqueue(m as RuntimeMsg);
    });
    this.unlisten = await listen<RuntimeMsg>("runtime://message", (e) => {
      this.enqueue(e.payload);
    });
    await this.send({ v: PROTOCOL_VERSION, type: "hello", client: "tauri", protocol: PROTOCOL_VERSION });
    this.connected = true;
  }

  disconnect(): void {
    this.unlisten?.();
    this.unlisten = null;
    this.unlistenBatch?.();
    this.unlistenBatch = null;
    this.connected = false;
    this.queue = [];
    this.drafts.clear();
  }

  onMessage(listener: Listener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /** 入队 + 去重；requestAnimationFrame 批量 flush（降低高频状态更新成本，
   *  但下一帧必出，首个可见更新不被长时间缓存）。 */
  private enqueue(msg: RuntimeMsg): void {
    // 仅在后续工具调用确认这一轮是中间步骤时才发布正文，不逐片刷新 React。
    const id = JSON.stringify([msg.task_id, msg.run_id]);
    if (msg.type === "event" && msg.event === "delta") {
      const { round, text } = msg.data;
      if (typeof round !== "number" || typeof text !== "string") return;
      const prev = this.drafts.get(id);
      if (prev && msg.seq <= prev.seq) return;
      this.drafts.set(id, { round, seq: msg.seq, text: (prev?.round === round ? prev.text : "") + text });
      return;
    }
    if (msg.task_id && msg.run_id && typeof msg.seq === "number" && msg.seq >= 0) {
      // 排队状态与启动后的 running 都从 seq 0 起算，状态迁移不能当重复包丢掉。
      const key = msg.type === "status"
        ? `${msg.task_id}:${msg.run_id}:${msg.seq}:${msg.state}`
        : `${msg.task_id}:${msg.run_id}:${msg.seq}`;
      if (this.seen.has(key)) return;
      this.seen.add(key);
      // 防止无限增长：每个 run 保留最近 20000 个 key 足够
      if (this.seen.size > 100000) this.seen.clear();
    }
    if (msg.type === "event" && msg.event === "tool_call") {
      const note = this.drafts.get(id)?.text.trim();
      this.drafts.delete(id);
      if (note && !/<\/?(?:think|thinking|tool_call|arg_key)\b/i.test(note)) {
        msg = { ...msg, data: { ...msg.data, progressText: note } };
      }
    } else if (msg.type === "final" ||
      (msg.type === "status" && ["done", "cancelled", "failed"].includes(msg.state)) ||
      (msg.type === "event" && ["model_message", "error", "permission_denied", "done"].includes(msg.event))) {
      this.drafts.delete(id);
    }
    this.queue.push(msg);
    // 思考与工具事件跟随下一帧批量推送。
    if (this.flushScheduled) return;
    this.flushScheduled = true;
    if (typeof requestAnimationFrame === "function" && !document.hidden) {
      requestAnimationFrame(this.flushNow);
      // 最小化可能挂起已排队的帧，不能让独立终端等不到审批。
      setTimeout(() => { if (this.flushScheduled && document.hidden) this.flushNow(); }, 80);
    }
    else setTimeout(this.flushNow, 0);
  }

  private flushNow = (): void => {
    this.flushScheduled = false;
    const batch = this.queue;
    this.queue = [];
    for (const m of batch) for (const l of this.listeners) l(m);
  };

  /** 直接喂一条消息（测试/模拟用，跳过 Tauri 传输）。 */
  inject(msg: RuntimeMsg): void {
    this.enqueue(msg);
  }

  async send(cmd: Command): Promise<void> {
    // Rust 侧命令名 = ipc_send，payload 为 JSON 字符串
    await invoke("ipc_send", { json: JSON.stringify(cmd) });
  }

  async startTask(taskId: string, runId: string, input: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "task.start", task_id: taskId, run_id: runId, input });
  }

  async cancelTask(taskId: string, runId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "task.cancel", task_id: taskId, run_id: runId });
  }

  async replyApproval(taskId: string, runId: string, allow: boolean, request_seq:number): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "approval.reply", request_seq, task_id: taskId, run_id: runId, allow });
  }

  // ---- v1 扩展：会话管理 ----
  async refreshSession(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "session.state" });
  }
  async createSession(name: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "session.create", name });
  }
  async switchSession(sessionId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "session.switch", session_id: sessionId });
  }
  async renameSession(sessionId: string, name: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "session.rename", session_id: sessionId, name });
  }
  async deleteSession(sessionId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "session.delete", session_id: sessionId });
  }

  // ---- v1 扩展：通讯 ----
  async interopState(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "interop.state" });
  }
  async interopQr(regenerate = false, wsUrl?: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "interop.qr", regenerate, ws_url: wsUrl });
  }
  async interopRelayConfig(wsUrl: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "interop.relay_config", ws_url: wsUrl });
  }
  async interopUnpair(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "interop.unpair" });
  }
  async interopAccept(taskId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "interop.task_accept", task_id: taskId });
  }
  async interopReject(taskId: string, reason?: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "interop.task_reject", task_id: taskId, reason });
  }
  async interopSendTask(title: string, goal: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "interop.task_send", title, goal });
  }
  async interopChatSend(text: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "interop.chat_send", text });
  }
  async interopCancelTask(taskId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "interop.task_cancel", task_id: taskId });
  }
  async interopMobilePushConfig(enabled: boolean): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "interop.mobile_push_config", enabled });
  }
  async interopAutoAcceptConfig(enabled: boolean): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "interop.auto_accept_config", enabled });
  }
  async interopTestNotify(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "interop.test_notify" });
  }
  async chatState(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.state" });
  }
  async chatHistory(target: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.history", target });
  }
  async chatSend(target: string, text: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.send", target, text });
  }
  async chatSendTask(payload: ChatTaskCreatePayload): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.task.create", ...payload });
  }
  async chatTaskCancel(target: string, taskId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.task.cancel", target, task_id: taskId });
  }
  async chatTaskRetry(target: string, taskId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.task.retry", target, task_id: taskId });
  }
  async chatOpenFile(path: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.file.open", path });
  }
  async chatNewGroup(name: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.new_group", name });
  }
  async chatAddMember(target: string, peerId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.add_member", target, peer_id: peerId });
  }
  async chatAddExternal(target: string, name: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.add_external", target, name });
  }
  async chatOpenExternal(id: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.open_external", id });
  }
  async chatGroupRemove(target: string, peerId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.group_remove", target, peer_id: peerId });
  }
  async chatRename(target: string, name: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.rename", target, name });
  }
  async chatDelete(target: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.delete", target });
  }
  async chatClearHistory(target: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.clear_history", target });
  }
  async chatAgentSave(payload: ChatAgentPayload): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.agent_save", ...payload });
  }
  async chatAgentDelete(id: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.agent_delete", id });
  }
  async chatAgentTest(id: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.agent_test", id });
  }
  async chatAgentToggle(id: string, enabled: boolean): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.agent_toggle", id, enabled });
  }
  async chatAgentRename(id: string, name: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.agent_rename", id, name });
  }
  async chatRestoreBuiltins(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "chat.builtins_restore" });
  }

  // ---- v1 扩展：星图 ----
  async getArchive(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "archive.get" });
  }

  // ---- v1 扩展：权限档位 ----
  async getPermission(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "permission.get" });
  }
  async setPermission(level: "full" | "smart" | "manual" | "readonly"): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "permission.set", level });
  }

  async setPermissionDefault(level: "full" | "smart" | "manual" | "readonly"): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "permission.set_default", level });
  }

  async setHostWrite(enabled: boolean): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "host_write.set", enabled });
  }

  // ---- 项目模式 ----
  async createProject(name: string, path: string, sessionName?: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "project.create", name, path, session_name: sessionName });
  }
  async listProjects(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "project.list" });
  }
  async deleteProject(projectId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "project.delete", project_id: projectId });
  }
  async moveSession(session_id:string, project_id:string):Promise<void> {
    await this.send({v:PROTOCOL_VERSION,type:"session.move",session_id,project_id});
  }
  async newSessionInProject(projectId: string, name?: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "session.new_in_project", project_id: projectId, name });
  }

  // ---- 右侧工具面板 ----
  /** 内嵌 iframe 被站点拒绝时的兜底：runtime 校验协议后交系统浏览器。 */
  async openExternal(url: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "browser.open", url });
  }
  async listFiles(path: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "fs.list", path });
  }
  async readFile(path: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "fs.read", path });
  }

  /** 原生工作台请求-响应（带 ticket 匹配，兼容独立小窗全局广播）。 */
  workbenchRequest<T = unknown>(op: string, args: Record<string, unknown> = {}, timeoutMs = 240000): Promise<T> {
    const ticket = crypto.randomUUID();
    return new Promise<T>((resolve, reject) => {
      const finish = (err?: unknown, value?: T) => {
        clearTimeout(timer);
        off();
        if (err) reject(err); else resolve(value as T);
      };
      const timer = setTimeout(() => finish(Error(`工作台请求超时：${op}`)), timeoutMs);
      const off = this.onMessage((m) => {
        if (m.type !== "workbench.reply" || m.ticket !== ticket) return;
        if (m.ok) finish(undefined, m.data as T);
        else finish(Error(m.error || `工作台操作失败：${op}`));
      });
      void this.send({ v: PROTOCOL_VERSION, type: "workbench.request", ticket, op, args }).catch((e) => {
        finish(e instanceof Error ? e : Error(String(e)));
      });
    });
  }

  /** 原生无限画布请求-响应（与 canvas_* 工具共享同一 CanvasStore/Engine）。 */
  canvasRequest<T = unknown>(op: string, args: Record<string, unknown> = {}, timeoutMs = 360000): Promise<T> {
    const ticket = crypto.randomUUID();
    return new Promise<T>((resolve, reject) => {
      const finish = (err?: unknown, value?: T) => {
        clearTimeout(timer);
        off();
        if (err) reject(err); else resolve(value as T);
      };
      const timer = setTimeout(() => finish(Error(`画布请求超时：${op}`)), timeoutMs);
      const off = this.onMessage((m) => {
        if (m.type !== "canvas.reply" || m.ticket !== ticket) return;
        if (m.ok) finish(undefined, m.data as T);
        else finish(Error(m.error || `画布操作失败：${op}`));
      });
      void this.send({ v: PROTOCOL_VERSION, type: "canvas.request", ticket, op, args }).catch((e) => {
        finish(e instanceof Error ? e : Error(String(e)));
      });
    });
  }

  // ---- 附件 / 消息动作 / 分享 ----
  async dropAttachment(file:File):Promise<void>{
    if(file.size>10*1024*1024)throw Error(file.name+" 超过 10 MB");
    const payload=await new Promise<string>((resolve,reject)=>{
      const reader=new FileReader();
      reader.onload=()=>resolve(String(reader.result).split(",")[1]??"");
      reader.onerror=()=>reject(Error("无法读取 "+file.name));
      reader.readAsDataURL(file);
    });
    return this.waitForAttachment({name:file.name,payload});
  }
  private waitForAttachment(source:{name:string;payload:string}|{path:string;workspace?:string}){
    const ticket=crypto.randomUUID();
    return new Promise<void>((resolve,reject)=>{
      const finish=(err?:unknown)=>{
        clearTimeout(timer);
        unsubscribe();
        if(err)reject(err);else resolve();
      };
      const timer=setTimeout(()=>finish(Error("附件登记超时，请检查附件后再发送")),30000);
      const unsubscribe=this.onMessage(m=>{
        if(!("ticket" in m)||m.ticket!==ticket)return;
        if(m.type==="error")finish(Error(m.message));
        else if(m.type==="attachment.ready")finish();
      });
      void this.send({v:PROTOCOL_VERSION,type:"attachment.prepare",...source,ticket}).catch(finish);
    });
  }
  async prepareAttachment(path: string,workspace?:string): Promise<void> {
    await this.waitForAttachment({path,workspace});
  }
  async removeAttachment(id: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "attachment.remove", id });
  }
  async forkSession(index?: number, input?: string, taskId?: string, runId?: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "session.fork",
      ...(index !== undefined ? { index } : {}),
      ...(input !== undefined ? { input } : {}),
      ...(taskId !== undefined ? { task_id: taskId } : {}),
      ...(runId !== undefined ? { run_id: runId } : {}) });
  }
  async openSideChat(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "sidechat.open" });
  }
  async sendSideChat(input: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "sidechat.send", input });
  }
  async setSideChatWrite(allow: boolean): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "sidechat.set_write", allow });
  }
  async approveSideChat(ticket: string, allow: boolean): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "sidechat.approve", ticket, allow });
  }
  async closeSideChat(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "sidechat.close" });
  }
  async retractMessage(index: number): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "message.retract", index });
  }
  async editMessage(index: number, input: string, taskId: string, runId: string, branch = false): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "message.edit", index, input,
      task_id: taskId, run_id: runId, branch });
  }
  async regenerate(index: number, input: string, taskId: string, runId: string, branch = false): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "task.regenerate", index, input,
      task_id: taskId, run_id: runId, branch });
  }
  async shareExport(path: string, content: string, count: number): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "share.export", path, content, count });
  }
  /** R0：只记录用户动作，不触发进化。 */
  async recordFeedback(kind: string, task: string, runId: string, note = ""): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "feedback.record", kind, task,
      run_id: runId, note });
  }
  async getBoundary(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "boundary.get" });
  }

  async getUsage(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "usage.get" });
  }

  async setUsageBudget(dailyTokenLimit: number): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "usage.set_budget", daily_token_limit: dailyTokenLimit });
  }

  /** 外部服务连接器：Token 加密保存/连通测试/启停（同步校验 GitHub 网络请求由 runtime 在线程池执行）。 */
  async connectorRequest<T = unknown>(op: string, args: Record<string, unknown> = {}, timeoutMs = 45000): Promise<T> {
    const ticket = crypto.randomUUID();
    return new Promise<T>((resolve, reject) => {
      const unsub = this.onMessage((m) => {
        if (m.type !== "connectors.reply" || m.ticket !== ticket) return;
        unsub(); clearTimeout(timer);
        if (m.ok) resolve(m.data as T);
        else reject(new Error(m.error || "连接器操作失败"));
      });
      const timer = setTimeout(() => { unsub(); reject(new Error("连接器请求超时")); }, timeoutMs);
      void this.send({ v: PROTOCOL_VERSION, type: "connectors.request", ticket, op, args }).catch((e) => {
        clearTimeout(timer); unsub(); reject(e);
      });
    });
  }

  async getTaskBudgetPolicy(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "budget.policy_get" });
  }

  async setTaskBudgetPolicy(patch: Partial<TaskBudgetPolicy>): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "budget.policy_set", patch });
  }
  async getComputerPolicy(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "computer.policy_get" });
  }
  async setComputerPolicy(patch: Partial<ComputerPolicy>): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "computer.policy_set", patch });
  }
  async triggerRsi(tags: string[] = []): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "rsi.trigger", tags });
  }
  async validateCandidate(nodeId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "rsi.validate", node_id: nodeId });
  }
  async startTrial(nodeId: string, scope: string, maxN = 20): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "rsi.trial_start",
      node_id: nodeId, scope, max_n: maxN });
  }
  async stopTrial(trialId: string, reason = ""): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "rsi.trial_stop",
      trial_id: trialId, reason });
  }
  async trialReport(trialId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "rsi.trial_report", trial_id: trialId });
  }
  async approveActive(trialId: string, approvedBy: string, reason = ""): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "rsi.promote_active",
      trial_id: trialId, approved_by: approvedBy, reason });
  }
  async rejectTrial(trialId: string, reason = ""): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "rsi.reject", trial_id: trialId, reason });
  }
  async checkRollback(nodeId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "rsi.rollback", node_id: nodeId });
  }
  async getMetaPolicy(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "rsi.meta_status" });
  }
  async proposeMetaPolicy(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "rsi.meta_propose" });
  }
  async approveMetaPolicy(version: number, approvedBy = "本机所有者"): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "rsi.meta_approve",
      version, approved_by: approvedBy });
  }
  async getMcpStatus(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "mcp.status" });
  }
  async getMcpConfig(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "mcp.config_get" });
  }
  async setMcpConfig(text: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "mcp.config_set", text });
  }
  async reloadMcp(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "mcp.reload" });
  }
  // ---- 消息通道（Telegram / 飞书 / 钉钉 / 企微 / Discord 推送） ----
  async getChannelState(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "channel.state" });
  }
  async getChannelConfig(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "channel.config_get" });
  }
  async setChannelConfig(patch: ChannelConfigPatch): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "channel.config_set", patch });
  }
  async testChannel(platform: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "channel.test", platform });
  }
  async reloadChannels(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "channel.reload" });
  }
  async getModelConfig(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "model.config_get" });
  }
  async getSearchConfig(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "search.config_get" });
  }
  async setSearchConfig(patch: SearchConfigPatch): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "search.config_set", patch });
  }
  async testSearchConfig(patch: SearchConfigPatch, query?: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "search.config_test", patch, query });
  }
  async setModelConfig(cfg: { backend: string; base_url: string; api_key: string;
      model: string; headers: Record<string, string>; context_window?: number | string;
      provider_id?: string; provider_name?: string }): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "model.config_set", ...cfg });
  }
  async testModelConfig(cfg: { backend: string; base_url: string; api_key: string;
      model: string; headers: Record<string, string>; context_window?: number | string;
      provider_id?: string }): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "model.config_test", ...cfg });
  }
  async runModelFingerprint(cfg: { backend: string; base_url: string; api_key: string;
      model: string; headers: Record<string, string>; context_window?: number | string;
      provider_id?: string; provider_name?: string; samples?: number }): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "model.fingerprint_run", ...cfg });
  }
  async setModelFingerprintBaseline(key: string, snapshotId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "model.fingerprint_baseline",
      key, snapshot_id: snapshotId });
  }
  async setModelFingerprintSchedule(cfg: {
      enabled: boolean; interval_minutes: number; samples?: number }): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "model.fingerprint_schedule_set", ...cfg });
  }
  async switchModelProvider(providerId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "model.provider_switch", provider_id: providerId });
  }
  async deleteModelProvider(providerId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "model.provider_delete", provider_id: providerId });
  }
  async setModelRouting(cfg: { roles: Record<string, string>; fallback_ids: string[] }): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "model.routing_set", ...cfg });
  }
  async drillModelFailover(role = "main"): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "model.drill_failover", role });
  }
  async getSkillStatus(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "skill.status" });
  }
  async getSkillConfig(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "skill.config_get" });
  }
  async setSkillConfig(text: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "skill.config_set", text });
  }
  async reloadSkills(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "skill.reload" });
  }
  async generateSkillRequirements(name: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "skill.requirements_generate", name });
  }
  async generateSkillLock(name: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "skill.lock_generate", name });
  }
  async getSkillMarket(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "skill.market_list" });
  }
  async addRemoteSkillMarket(url: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "skill.market_add_remote", url });
  }
  async refreshRemoteSkillMarket(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "skill.market_refresh_remote" });
  }
  async addSkillMarket(source: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "skill.market_add", source });
  }
  async installMarketSkill(name: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "skill.market_install", name });
  }
  async publishMarketSkill(name: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "skill.market_publish", name });
  }
  async removeMarketSkill(name: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "skill.market_remove", name });
  }
  async verifySkillCt(name: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "skill.ct_verify", name });
  }
  async anchorSkillCt(name: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "skill.ct_anchor", name });
  }

  // ---- 被打断的对话轮次（S5-2）----
  async listInterrupted(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "task.interrupted_list" });
  }
  async dismissInterrupted(runId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "task.interrupted_dismiss", run_id: runId });
  }

  async dismissCheckpoint(checkpointId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "task.checkpoints_dismiss", checkpoint_id: checkpointId });
  }

  async resumeCheckpoint(taskId: string, runId: string, checkpointId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "task.checkpoints_resume",
      checkpoint_id: checkpointId, task_id: taskId, run_id: runId });
  }

  // ---- 文件改动撤销（UI 按钮；runtime 按记录恢复/删除并推 file.changed(revert)) ----
  async revertFile(sessionId: string, changeId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "file.revert",
                      session_id: sessionId, change_id: changeId });
  }

  // ---- 定时任务（S4）----
  async getScheduleState(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "schedule.list" });
  }
  async moveScheduleOnce(job_id:string, source:string, target:string):Promise<void> {
    await this.send({v:PROTOCOL_VERSION,type:"schedule.move_once",job_id,source,target});
  }
  async saveScheduleJob(job: ScheduleJobDraft): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "schedule.save", job });
  }
  async deleteScheduleJob(jobId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "schedule.delete", job_id: jobId });
  }
  async toggleScheduleJob(jobId: string, enabled: boolean): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "schedule.toggle", job_id: jobId, enabled });
  }
  async runScheduleNow(jobId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "schedule.run_now", job_id: jobId });
  }
  async cancelScheduleRun(jobId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "schedule.cancel", job_id: jobId });
  }
  async getScheduleRuns(jobId = "", limit = 20): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "schedule.runs", job_id: jobId, limit });
  }

  // ---- 业务任务中心 ----
  async getBusinessState(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "business.list" });
  }
  async getBusinessTask(taskId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "business.get", task_id: taskId });
  }
  async saveBusinessTask(task: BusinessTaskDraft): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "business.save", task });
  }
  async deleteBusinessTask(taskId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "business.delete", task_id: taskId });
  }
  async runBusinessTask(taskId: string, resume = false): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "business.run", task_id: taskId, resume });
  }
  async retryBusinessTask(taskId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "business.retry", task_id: taskId });
  }
  async cancelBusinessTask(taskId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "business.cancel", task_id: taskId });
  }
  async approveBusinessTask(taskId: string, stepId: string, approved: boolean, note = ""): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "business.approve",
                      task_id: taskId, step_id: stepId, approved, note });
  }
  async pushBusinessTask(taskId: string, targets?: string[]): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "business.push",
                      task_id: taskId, ...(targets ? { targets } : {}) });
  }
  async openBusinessArtifact(taskId: string, path: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "business.open_artifact", task_id: taskId, path });
  }

  async toggleBusinessTrigger(taskId: string, enabled: boolean): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "business.trigger_toggle", task_id: taskId, enabled });
  }

  async previewBusinessTrigger(trigger: BusinessTrigger): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "business.trigger_preview", trigger });
  }

  async testBusinessTrigger(taskId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "business.trigger_test", task_id: taskId });
  }

  async saveBusinessTemplate(template: Partial<BusinessTemplate>): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "business.template_save", template });
  }

  async deleteBusinessTemplate(templateId: string): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "business.template_delete", template_id: templateId });
  }

  // ---- 项目记忆 / 个人知识库 ----
  async getKnowledgeState(scope = ""): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "knowledge.state", scope });
  }
  async addKnowledge(payload: {
    title: string; content: string; kind?: string; tags?: string; scope?: string;
    importance?: number; pinned?: boolean; links?: string[];
  }): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "knowledge.add", ...payload });
  }
  async updateKnowledge(payload: {
    id: string; title?: string; content?: string; kind?: string; tags?: string;
    importance?: number; pinned?: boolean; scope?: string;
  }): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "knowledge.update", ...payload });
  }
  async deleteKnowledge(id: string, scope = ""): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "knowledge.delete", id, scope });
  }
  async linkKnowledge(source: string, target: string, relation = "related", scope = ""): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "knowledge.link", source, target, relation, scope });
  }
  async unlinkKnowledge(edgeId: string, scope = ""): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "knowledge.unlink", edge_id: edgeId, scope });
  }
  async importKnowledge(text: string, scope = "", tags = "", kind = "note"): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "knowledge.import", text, scope, tags, kind });
  }
  async acceptKnowledgeCandidate(id: string, scope = ""): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "knowledge.inbox_accept", id, scope });
  }
  async dismissKnowledgeCandidate(id: string, scope = ""): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "knowledge.inbox_dismiss", id, scope });
  }
  async acceptAllKnowledgeCandidates(scope = ""): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "knowledge.inbox_accept_all", scope });
  }
  async backfillPersonalFacts(scope = "global"): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "knowledge.backfill_facts", scope });
  }

  async shutdown(): Promise<void> {
    await this.send({ v: PROTOCOL_VERSION, type: "shutdown" });
    this.disconnect();
  }
}

export const ipc = new IpcClient();
