/** Desktop IPC 协议 v1 的 TypeScript 类型入口。
 *  与 docs/IPC-PROTOCOL.md / runtime/protocol.py 一一对应；按协议域拆分为子模块，
 *  此处统一再导出，调用方继续从 "@types/ipc"（"../types/ipc"）导入即可。
 */
export * from "./core";
export * from "./snapshot";
export * from "./chat";
export * from "./evolution";
export * from "./boundary";
export * from "./skills";
export * from "./channels";
export * from "./scheduler";
export * from "./business";
export * from "./knowledge";
export * from "./interrupted";
export * from "./usage";
export * from "./files";
export * from "./model";
export * from "./search";
export * from "./interop";
export * from "./messages";
