import rehypeHighlight from "rehype-highlight";
import type { Element, ElementContent, Root } from "hast";

/**
 * 与 rehype-highlight 输出 100% 一致的缓存包装。
 *
 * 原插件每次挂载都会 createLowlight(common) 重建 37 门语言库，并对每段代码
 * 重跑 highlight.js。这里复用单个 rehypeHighlight() 转换器：首次由原插件亲自
 * 转换真实节点，把转换后的 className 与 children 深拷贝存入有界 LRU；命中时
 * 只回填克隆结果，不改动任何标签、属性或高亮类名规则。
 */
type HastChild = Element["children"][number];
type PropsClassName = Element["properties"]["className"];

interface CachedCode {
  hadClassName: boolean;
  className: PropsClassName;
  children: HastChild[];
}

const CACHE_MAX = 400;
const cache = new Map<string, CachedCode>();
const stats = { hits: 0, misses: 0 };

/** 只读缓存统计，供测试与性能核对使用。 */
export function highlightCacheStats() {
  return { hits: stats.hits, misses: stats.misses, size: cache.size };
}
const baseHighlight = rehypeHighlight();
const noopFile = { message() { /* 仅省略 vfile 告警消息，不影响渲染树 */ } };

function clone<T>(value: T): T {
  if (typeof structuredClone === "function") return structuredClone(value);
  return JSON.parse(JSON.stringify(value)) as T;
}

function textOf(node: ElementContent): string {
  if (node.type === "text") return node.value;
  if (node.type === "element") {
    let out = "";
    for (const child of node.children) out += textOf(child);
    return out;
  }
  return "";
}

function isPreCode(node: Element, parent: ElementContent | Root): boolean {
  return (
    node.tagName === "code" &&
    parent.type === "element" &&
    parent.tagName === "pre"
  );
}

function inputKey(node: Element): string {
  const text = node.children.map(textOf).join("");
  return `${text.length}:${text}${JSON.stringify(node.properties.className ?? null)}`;
}

function readEntry(node: Element): CachedCode {
  return {
    hadClassName: Object.prototype.hasOwnProperty.call(node.properties, "className"),
    className: clone(node.properties.className),
    children: clone(node.children),
  };
}

function applyEntry(node: Element, entry: CachedCode): void {
  if (!entry.hadClassName) delete node.properties.className;
  else node.properties.className = clone(entry.className);
  node.children = clone(entry.children);
}

/** rehype 插件入口：与 rehypeHighlight() 用法一致。 */
export default function rehypeHighlightCached() {
  return function transform(tree: Root) {
    const misses: Array<[Element, string]> = [];

    const walk = (current: Element | Root) => {
      for (const child of current.children) {
        if (child.type !== "element") continue;
        if (isPreCode(child, current)) {
          const key = inputKey(child);
          const hit = cache.get(key);
          if (hit) {
            stats.hits += 1;
            // LRU 续期后回填克隆结果
            cache.delete(key);
            cache.set(key, hit);
            applyEntry(child, hit);
          } else {
            stats.misses += 1;
            misses.push([child, key]);
          }
        }
        walk(child);
      }
    };
    walk(tree);

    if (misses.length > 0) {
      const wrapperRoot: Root = {
        type: "root",
        children: misses.map(([el]) => ({
          type: "element",
          tagName: "pre",
          properties: {},
          children: [el],
        })),
      };
      baseHighlight(wrapperRoot, noopFile as never);
      for (const [el, key] of misses) {
        if (cache.size >= CACHE_MAX) {
          const oldest = cache.keys().next().value;
          if (oldest !== undefined) cache.delete(oldest);
        }
        cache.set(key, readEntry(el));
      }
    }
  };
}
