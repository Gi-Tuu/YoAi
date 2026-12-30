import { lazy, Suspense, type ComponentType, type ReactElement } from "react";

/**
 * 轻量代码分包包装：模块未加载时按需 import()，加载后缓存组件类型并直接同步渲染。
 * 已预载模块不会进入 Suspense fallback，首切页面无额外占位闪烁，行为与静态 import 一致。
 */
export function createLazyPage<C extends ComponentType<any>>(
  load: () => Promise<{ default: C }>,
): { View: (props: React.ComponentProps<C>) => ReactElement; preload: () => Promise<void> } {
  let cached: C | null = null;
  const loadOnce = () =>
    load().then((m) => {
      cached = m.default;
      return m;
    });
  const LazyInner = lazy(loadOnce);

  function View(props: React.ComponentProps<C>): ReactElement {
    if (cached) {
      const C = cached;
      return <C {...props} />;
    }
    return (
      <Suspense fallback={null}>
        <LazyInner {...props} />
      </Suspense>
    );
  }

  return { View, preload: () => loadOnce().then(() => undefined) };
}
