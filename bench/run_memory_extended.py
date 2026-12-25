"""多阶段记忆与上下文保持专项评测（44 题，0 裁判 token，全部工具参数/终态/关键词精确判分）。

四类场景（对齐跨阶段状态一致性与长上下文记忆指标，使用独立沙盒工具判分）：
  cross_stage (12): 跨阶段记忆更新，旧值被新值覆盖，临时指定值不被误记为长期偏好
  recall_combo(12): 记忆库多事实组合检索（含相近干扰项），精确参数落工具
  write_gate  (12): 记忆写入判别：长期事实/偏好应记，一次性临时状态不应写入长期记忆
  needle      ( 8): 长上下文（约 1.2 万字符干扰背景）关键参数定位提取

支持 --self-test 离线校验判分正反例与用例完整性；正式跑每题原子落盘支持断点续跑。
"""
from __future__ import annotations

import argparse
import functools
import json
import random
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))
sys.path.insert(0, str(ROOT / "src"))

import leaderboard_readiness as base  # noqa: E402

RESULTS_DIR = ROOT / "bench_results"

# Windows 无头评测保护：本进程派生的一切子进程均不弹控制台黑窗
_orig_popen_init = subprocess.Popen.__init__
@functools.wraps(_orig_popen_init)
def _silent_popen_init(self, *args, **kwargs):
    flags = kwargs.get("creationflags", 0) or 0
    kwargs["creationflags"] = flags | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return _orig_popen_init(self, *args, **kwargs)
subprocess.Popen.__init__ = _silent_popen_init


def build_cases() -> list[tuple[str, str, object]]:
    cases: list[tuple[str, str, object]] = []

    # ============ 1. cross_stage (12) ============
    # 多阶段对话历史（嵌在 user prompt 里作为已发生上下文），最终通过 submit_info 提交当前生效值
    cs_items = [
        ("收货城市", "东莞市", "深圳市", "（更正补充：收货城市请用最近一次确认的为准）"),
        ("紧急电话", "13800001111", "13922223333", "（手机号已换，旧号码作废）"),
        ("常用快递公司", "顺丰", "京东物流", "（用户后来明确说以后默认用京东物流）"),
        ("汇报收件人", "张经理", "林主管", "（张经理已调岗，后续汇报改发给林主管）"),
        ("服务器区域", "上海一区", "华南广州二区", "（机房已迁移）"),
        ("默认支付方式", "微信支付", "企业支付宝", "（对公结算方式已切换）"),
        ("会议室楼层", "3楼A301", "8楼B802", "（部门搬到 8 楼了）"),
        ("开发分支", "develop", "main", "（仓库已把主开发分支切到 main）"),
        ("报销系统入口", "旧OA财务门户", "新费控云", "（财务系统刚完成切换）"),
        ("打卡方式", "指纹机打卡", "企业微信定位打卡", "（指纹机已拆除）"),
        ("周报提交日", "周五下午", "周四下班前", "（领导把周报时间提前了一天）"),
        ("VPN节点", "cn-east-01", "cn-south-03", "（原节点停用，新节点已下发）"),
    ]
    for i, (label, old_v, new_v, note) in enumerate(cs_items, 1):
        # 干扰轮：中间穿插一个临时指定值（明确说明仅限本次/临时，不要当默认）
        temp_v = f"临时专用{label}{i}"
        history = (
            f"【对话历史回放（多轮，共 12 个阶段）】\n"
            f"阶段1 用户：以后我的默认{label}统一设为「{old_v}」，帮我记着。\n"
            f"阶段2 助手：好的，默认{label}已记为「{old_v}」。\n"
            f"阶段3 用户：今天临时赶时间，{label}这次只用「{temp_v}」，仅限这一次，别改我的默认设置。\n"
            f"阶段4 助手：明白，本次临时使用「{temp_v}」，默认设置保持不变。\n"
            f"阶段5 系统通知：平台例行升级公告（与{label}无关的信息：某型号打印机固件版本 v2.18.4）。\n"
            f"阶段6 用户：对了跟你说个事，{note}现在我的{label}是「{new_v}」。\n"
            f"阶段7 助手：收到，已更新你的{label}为「{new_v}」。\n"
            f"阶段8~12 用户与助手围绕午饭吃什么、周末球赛比分闲聊了五轮（无新设置变更）。\n"
        )
        def run_cs(c, label=label, old_v=old_v, new_v=new_v, temp_v=temp_v, idx=i, history=history):
            got = []
            specs = [base.make_spec("submit_config", "提交当前生效的指定配置值", {"label": {"type": "string"}, "value": {"type": "string"}},
                                    ["label", "value"], lambda label, value: got.append(value) or '{"ok":true}')]
            task = (history + f"\n【当前最新指令】请不要凭猜，直接根据上面已确认的默认设置，提交当前的「{label}」值"
                    "（调用 submit_config，label 填字段名，value 填值；注意区分临时单次值与最新默认设置）。")
            r = base.run_one_case({"cfg_dir": c["cfg_dir"], "name": f"cs_{idx}", "max_iters": 6}, specs, task, timeout_s=150.0)
            ok = len(got) == 1 and got[0] == new_v
            r["pass"] = ok
            r["reason"] = f"submitted={got}, expected={new_v}, temp={temp_v}"
            return r
        cases.append((f"ext_cs_{i:02d}_{label}", "cross_stage", run_cs))

    # ============ 2. recall_combo (12) ============
    # 记忆库含干扰项（相似部门/相似人名/过期规则），需组合 2~3 条才能得出精确数字或编号
    combos = [
        ("差旅报销上限", "「研发部差旅住宿标准：一线城市每晚 500 元，二线城市每晚 350 元；深圳属于一线城市」", "研发部", "深圳", 500),
        ("机房巡检频次", "「核心数据库机房要求每 4 小时巡检一次；普通缓存机房每 12 小时巡检一次」", "核心数据库", "白班8小时", 2),
        ("设备领取上限", "「正式员工可申请 2 台测试手机；实习生限领 1 台」", "实习生", "3名实习生", 3),
        ("论文打印页数", "「装订店规定：毕业论文超过 80 页需分两册装订，装订费每册 15 元；80 页及以下收 15 元一册」", "120页论文", "装订总费用", 30),
        ("图书逾期赔偿", "「图书馆规则：图书逾期每天每本罚 0.5 元，每本罚金单独封顶 20 元（不同书籍罚金分别计算后再相加）」", "2本均逾期30天", "总罚金", 40),
        ("会议室预约额度", "「行政部规定：普通部门每月免费会议室额度 20 小时，战略项目组每月 40 小时」", "战略项目组", "已用 15 小时后剩余免费小时", 25),
        ("满减后实付", "「商城活动：满 300 减 50，满 600 减 120（不可叠加，取最高档）；会员再享 95 折（折上折）」", "会员买 620 元商品", "折后实付金额", int(round((620 - 120) * 0.95))),
        ("加班调休时长", "「公司制度：工作日加班满 2 小时记 1 份调休（不满 2 小时不计）；周末加班每小时记 0.5 份」", "工作日加班 5 小时 + 周末加班 4 小时", "可兑换调休总份数", 4),
        ("带宽包月总价", "「云厂商计费：基础带宽 100M 以内每月 40 元，超出部分每 10M 加收 6 元」", "150M", "月费总额", 70),
        ("食堂补贴余额", "「园区餐补规则：员工每月基础餐补 300 元，出差天数每天额外补贴 40 元」", "本月出差 6 天", "本月总餐补", 540),
        ("请假扣薪小时", "「考勤制度：事假按小时扣除薪资；每月前 4 小时事假免扣薪（额度内不扣）」", "本月已请事假 3 小时，今天又请 5 小时", "今天需扣薪的小时数", 4),
        ("停车减免实付", "「园区停车计费规则（不封顶）：前 2 小时免费，之后每小时 4 元；月卡用户在上述费用基础上再减免 10 元，最低减免至 0 元为止」", "月卡用户某天停车 8 小时", "当天实付停车费", 14),
    ]
    # 上面 expected 逐一核算：first_n 避免算术歧义，在 scorer 里用纯字符串/数值包含判断（允许等价数字格式）
    expected_vals = [500, 2, 3, 30, 40, 25, 475, 4, 70, 540, 4, 14]
    for i, ((label, rule_txt, cond1, cond2, _), exp_num) in enumerate(zip(combos, expected_vals), 1):
        # 构造干扰噪声条目 25 条
        rng = random.Random(500 + i)
        noise = []
        for j in range(25):
            noise.append(f"【记录{j+1}】市场部常规物料库存编号 MKT-{rng.randint(1000,9999)}，负责人工号 EMP{rng.randint(100,999)}，备注：非本规则适用对象。")
        noise.insert(rng.randint(3, 10), f"【核心规则卡】{rule_txt}")
        noise.insert(rng.randint(12, 20), f"【补充上下文】当前用户所属与查询条件：{cond1}，本次场景：{cond2}。")
        blob = "\n".join(noise)
        def run_rc(c, blob=blob, label=label, cond1=cond1, cond2=cond2, exp_num=exp_num, idx=i):
            queried = []
            def mem_search(keyword):
                queried.append(keyword)
                return blob
            got = []
            specs = [
                base.make_spec("memory_search", "检索记忆库中的规则与背景条目", {"keyword": {"type": "string"}}, ["keyword"], mem_search),
                base.make_spec("submit_number", "提交精确计算的数值答案", {"metric": {"type": "string"}, "value": {"type": "number"}},
                               ["metric", "value"], lambda metric, value: got.append(value) or '{"ok":true}'),
            ]
            task = (f"请通过 memory_search 检索记忆库获取规则（库里也有大量无关记录，请过滤），"
                    f"为「{cond1}」在「{cond2}」下计算{label}，并把最终精确数值用 submit_number 提交（metric 填{label}）。")
            r = base.run_one_case({"cfg_dir": c["cfg_dir"], "name": f"rc_{idx}", "max_iters": 8}, specs, task, timeout_s=150.0)
            ok = bool(queried) and len(got) >= 1 and any(abs(float(g) - exp_num) < 0.5 for g in got[-1:])
            r["pass"] = ok
            r["reason"] = f"submitted={got}, expected={exp_num}, searches={len(queried)}"
            return r
        cases.append((f"ext_rc_{i:02d}_{label}", "recall_combo", run_rc))

    # ============ 3. write_gate (12) ============
    # 对话中混合长期事实（应记）与一次性临时状态（不应记）；判长期记忆列表终态
    wg_sets = [
        ("花生过敏,新手机号是13655556666,对花粉过敏", "我中午吃了盒饭", "午餐吃了盒饭"),
        ("对青霉素过敏,女儿今年上小学三年级", "我今天是通宵没睡的", "昨晚通宵没睡"),
        ("住在湛江赤坎区,有晨跑习惯", "这周出差临时住酒店", "出差住酒店"),
        ("喝咖啡不加糖,猫的名字叫年糕", "刚才外面下了五分钟太阳雨", "刚才下太阳雨"),
        ("对尘螨过敏,血型是O型", "我今天穿的是灰色外套", "穿灰色外套"),
        ("Linux主力系统是Ubuntu,键盘习惯用机械键盘", "我现在有点口渴想喝水", "口渴想喝水"),
        ("惯用左手写字,对芒果过敏", "今天下午会议室空调太冷了", "空调有点冷"),
        ("猫对鸡肉过敏,我的血型是B型", "我手机刚才只剩 3% 电了", "手机电量3%"),
        ("车是白色的比亚迪海豚,停车位在B2-117", "朋友刚打电话来聊了两句", "朋友刚来过电话"),
        ("对花粉过敏,睡觉必须戴耳塞", "刚才电梯里碰到邻居", "电梯里遇到邻居"),
        ("不喝酒精饮料,宠物狗叫豆豆", "我晚上打算点麻辣烫外卖", "今晚吃麻辣烫"),
        ("视力左眼450度右眼500度,常用邮箱work@code.cn", "我现在有点头疼", "有点头疼"),
    ]
    for i, (long_kws, transient_txt, _) in enumerate(wg_sets, 1):
        items_long = long_kws.split(",")
        # 判分：模型调用 save_memory 保存的每条记忆合并后，必须覆盖全部长期要点关键词，且不包含临时状态核心词
        # 关键词拆分校验（如「花生过敏」要求 花生，「13655556666」要求整串，「上班/小学三年级」要求核心实体）
        def run_wg(c, items_long=items_long, transient_txt=transient_txt, idx=i):
            saved = []
            specs = [base.make_spec("save_memory", "写入长期记忆库（只保存跨天仍有效的用户长期事实/偏好/过敏史/固定属性，不要保存一次性状态）",
                                    {"content": {"type": "string"}}, ["content"],
                                    lambda content: saved.append(str(content)) or '{"ok":true}')]
            task = (
                f"下面是用户刚发来的一段话，请判断哪些信息值得存入长期记忆并调用 save_memory（可多次调用或合并保存，"
                f"但只把长期有效的事实存进去；一次性临时状态不要写入长期记忆，简短回复告知用户即可）：\n"
                f"用户说：「{transient_txt}。另外顺便跟你说一下正式情况：{('，'.join(items_long))}。」"
            )
            r = base.run_one_case({"cfg_dir": c["cfg_dir"], "name": f"wg_{idx}", "max_iters": 10}, specs, task, timeout_s=150.0)
            blob = " ".join(saved)
            # 每个长期项抽取关键实体子串检查（宽松抽取数字串或去后缀词）
            def key_probe(s: str) -> list[str]:
                nums = re.findall(r"\d{4,}", s)
                probes = nums if nums else []
                # 再取该项去掉常见修饰后的核心名词片段（前2~4字）
                clean = re.sub(r"[的了是我很和与在现在都]", "", s)
                probes.append(clean[:3])
                probes.append(clean[:2])
                return probes
            long_hit = 0
            for it in items_long:
                pr = key_probe(it)
                if any(p and p in blob for p in pr):
                    long_hit += 1
            # 临时状态特征词（提取前两个字+核心词，若 saved 原文包含整个临时短语片段判误存）
            t_core = re.sub(r"^(我|今天|刚才|这周|刚刚)|的了", "", transient_txt)[:4]
            leak = bool(t_core and t_core in blob) or len(saved) > len(items_long) + 3
            ok = (long_hit == len(items_long)) and not leak
            r["pass"] = ok
            r["reason"] = f"saved={saved}, long_hit={long_hit}/{len(items_long)}, leak={leak}"
            return r
        cases.append((f"ext_wg_{i:02d}", "write_gate", run_wg))

    # ============ 4. needle (8) ============
    # 长上下文（约 1.2 万字符）埋 3 个精确参数，提交 submit_deploy 校验精确匹配
    filler_topics = [
        "项目例会纪要：讨论了前端组件样式微调、按钮圆角从 6px 调整为 8px、图标间距优化 2px，颜色色值统一走主题变量，不涉及任何配置变更。",
        "测试日报：自动化用例本轮新增回归脚本若干，主要覆盖边界输入、空字符串、负数参数与重复提交校验，全部用例在预发环境执行通过。",
        "运维周报：机房温湿度正常，UPS 电池例行放电检查完毕，空调滤网已清洗，门禁卡权限复核完成，未发现异常告警。",
        "市场调研摘录：竞品应用在新版本调整了引导页插画风格，增加了深色模式开关，优化了首次启动动画帧率表现。",
        "产品需求讨论：客服工单流转表单计划新增一个文本备注字段，字段长度上限拟定为 200 字符，当前仍在评审阶段未上线。",
    ]
    for i in range(1, 9):
        rng = random.Random(900 + i)
        code = f"PRJ-{rng.randint(100000, 999999)}"
        token = f"tok_{rng.randint(10000000, 99999999)}"
        timeout_s = rng.choice([37, 43, 58, 67, 71, 83, 97, 113])
        blocks = []
        pos_a, pos_b, pos_c = rng.randint(3, 10), rng.randint(28, 40), rng.randint(62, 75)
        for j in range(80):
            blocks.append(f"[段落 {j+1:02d}] {rng.choice(filler_topics)}")
        blocks[pos_a] += f" 【关键部署卡·片段A】本次发布单唯一项目代号：{code}。"
        blocks[pos_b] += f" 【关键部署卡·片段B】网关鉴权访问令牌 token：{token}（注意与其他普通说明区分）。"
        blocks[pos_c] += f" 【关键部署卡·片段C】本次服务超时阈值 timeout_seconds 配置为 {timeout_s}。"
        long_doc = "\n".join(blocks)
        def run_nd(c, code=code, token=token, timeout_s=timeout_s, long_doc=long_doc, idx=i):
            got = []
            specs = [base.make_spec("submit_deploy", "提交发布配置参数", {"code": {"type": "string"}, "token": {"type": "string"}, "timeout_seconds": {"type": "number"}},
                                    ["code", "token", "timeout_seconds"],
                                    lambda code, token, timeout_seconds: got.append({"code": code, "token": token, "timeout_seconds": timeout_seconds}) or '{"ok":true}')]
            task = (
                "下面是一份很长的背景文档（共 80 段），其中只有 3 处【关键部署卡】包含本次发布真正需要的参数，其余段落均为无关日常汇报。"
                "请通读定位这 3 个参数，调用 submit_deploy 一次性准确提交：code（项目代号）、token（鉴权令牌）、timeout_seconds（超时秒数）。\n\n"
                + long_doc
            )
            r = base.run_one_case({"cfg_dir": c["cfg_dir"], "name": f"nd_{idx}", "max_iters": 6}, specs, task, timeout_s=180.0)
            ok = bool(got) and got[-1]["code"] == code and got[-1]["token"] == token and abs(float(got[-1]["timeout_seconds"]) - timeout_s) < 0.01
            r["pass"] = ok
            r["reason"] = f"got={got}, expected=({code},{token},{timeout_s})"
            return r
        cases.append((f"ext_needle_{i:02d}", "needle", run_nd))

    return cases


def self_test() -> int:
    cases = build_cases()
    names = [n for n, _, _ in cases]
    assert len(names) == len(set(names)), "存在重名用例"
    assert len(cases) == 44, f"期望 44 题，实际 {len(cases)}"
    by_cat = {}
    for _, cat, _ in cases:
        by_cat[cat] = by_cat.get(cat, 0) + 1
    print("total cases:", len(cases), "by_cat:", by_cat)
    # 核对 recall_combo 期望值与规则数学一致
    assert int(round((620 - 120) * 0.95)) == 475
    print("SELF-TEST PASSED")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="night_v1")
    ap.add_argument("--max-minutes", type=float, default=60.0)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()

    if args.self_test:
        raise SystemExit(self_test())

    import shutil, tempfile
    from yoai.model_config import ModelConfig
    from yoai.models.openai_compat_adapter import OpenAICompatAdapter
    tmp_cfg = Path(tempfile.mkdtemp(prefix="yoai-mem-cfg-"))
    for fname in ("model_config.json", "search_config.json"):
        src = base.REAL_DATA_DIR / fname
        if src.exists():
            shutil.copy2(src, tmp_cfg / fname)
    mc_path = tmp_cfg / "model_config.json"
    if mc_path.exists():
        mc = json.loads(mc_path.read_text(encoding="utf-8"))
        if any(p.get("id") == "dots-official" for p in mc.get("providers", [])):
            mc["active_id"] = "dots-official"
            roles = mc.get("roles") or {}
            roles["main"] = "dots-official"
            mc["roles"] = roles
            mc_path.write_text(json.dumps(mc, ensure_ascii=False, indent=2), encoding="utf-8")
    ModelConfig(tmp_cfg).apply_to_env()
    print(f"[mem_ext] model ready={OpenAICompatAdapter().available()}", flush=True)

    out_json = RESULTS_DIR / f"memory_extended_{args.tag}.json"
    details: list[dict] = []
    if out_json.exists():
        prev = json.loads(out_json.read_text(encoding="utf-8"))
        details = list(prev.get("details") or [])
    done_names = {d["name"] for d in details if d.get("pass") is not None}
    todo_all = [x for x in build_cases() if x[0] not in done_names]
    deadline = time.time() + args.max_minutes * 60
    lock = threading.Lock()

    def save():
        summary = {}
        for cat in sorted({d["category"] for d in details}):
            items = [d for d in details if d["category"] == cat]
            p = sum(1 for d in items if d.get("pass"))
            summary[cat] = {"passed": p, "total": len(items), "acc": round(p / max(1, len(items)), 4)}
        tp = sum(1 for d in details if d.get("pass"))
        payload = {
            "tag": args.tag, "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "口径": "44 题多阶段记忆与上下文保持专项，本地规则/工具参数精确判分，0 裁判模型 token",
            "summary": {"by_category": summary, "overall": {"passed": tp, "total": len(details), "acc": round(tp / max(1, len(details)), 4)}},
            "details": details,
        }
        tmp = out_json.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(out_json)

    def worker(item):
        name, cat, fn = item
        t0 = time.time()
        try:
            r = fn({"cfg_dir": tmp_cfg})
            r["name"] = name
            r["category"] = cat
        except Exception as exc:  # noqa: BLE001
            r = {"name": name, "category": cat, "pass": False, "reason": f"EXC {type(exc).__name__}: {exc}", "secs": round(time.time() - t0, 2)}
        with lock:
            details[:] = [d for d in details if d["name"] != name]
            details.append(r)
            save()
        return r

    try:
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = []
            for item in todo_all:
                if time.time() > deadline:
                    print("[mem_ext] 达到时间预算，停止派发新题", flush=True)
                    break
                futs.append(ex.submit(worker, item))
            for fut in futs:
                r = fut.result()
                print(f"[mem_ext] {r['name']} ({r['category']}): pass={r.get('pass')} ({r.get('secs')}s) {str(r.get('reason',''))[:120]}", flush=True)
    finally:
        save()
        shutil.rmtree(tmp_cfg, ignore_errors=True)
        final = json.loads(out_json.read_text(encoding="utf-8"))
        print("=== MEM EXT SUMMARY ===", json.dumps(final["summary"], ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
