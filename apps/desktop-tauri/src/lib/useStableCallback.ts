import { useCallback, useRef } from "react";

/**
 * 返回引用恒定、调用时转发到最新闭包的函数。
 * 用于跨层级传回调时避免破坏子组件 memo，同时绝不捕获过期 state。
 */
export function useStableCallback<A extends unknown[], R>(
  fn: (...args: A) => R,
): (...args: A) => R {
  const ref = useRef(fn);
  ref.current = fn;
  return useCallback((...args: A) => ref.current(...args), []);
}
