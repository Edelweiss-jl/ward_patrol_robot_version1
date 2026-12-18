"""Rebuild the evidence table and paired bootstrap intervals from recorded runs."""
import csv
import json
from pathlib import Path
from random import Random
from statistics import mean
from tools.paired_training import ROOT, SUITES

DOCS = Path(__file__).resolve().parents[1]/"docs"
LABEL = dict(fixed_rules="纯规则＋固定顺序",batch_only="仅批次学习",mixed="四车混行",maze="错位隔墙",rush="五车争梯",crossing="行人横穿",all="总体",
             baseline="普通调度",rules="纯规则",combined="联合",constant="固定方案",previous="上一版联合",
             dispatch="单派车",local="单避障",team="单协同")


def interval(pairs):
    rng = Random(42)
    n = len(pairs)
    means = sorted(sum(rng.choices(pairs,k=n))/n for _ in range(5000))
    return f"[{means[124]:.2f}, {means[4874]:.2f}]"


def main():
    report = json.loads((ROOT/"actors.json").read_text(encoding="utf8"))["report"]
    data = report["comparison"]
    keys = [(r["seed"],r["suite"]) for r in data["rules"]]
    assert len(set(keys))==len(keys)
    lines = ["# 联合调度独立测试", "",
             f"训练集 5000000–5000255，验证集 6000000–6000047，独立测试 {keys[0][0]}–{keys[-1][0]}。每组 6 项任务，每秒 4 步，80 秒截断。超时计入均值。",
             f"选中第 {report['selected']} 批，正则系数 {report['penalty']}。固定方案使用训练集平均得分最高的「{report['constant']}」。",
             "", "每轮等待为车队所有车辆累计的交通等待、候梯、让行时间。能耗为车队累计电量消耗，单位为百分点。受阻是事件数。", "",
             "| 场景 | 策略 | 完成 | 平均秒 | 等待车秒 | 能耗 | 受阻 |",
             "|---|---|---:|---:|---:|---:|---:|"]
    with (DOCS/"联合策略逐场对照.csv").open("w",newline="",encoding="utf-8-sig") as f:
        out = csv.writer(f)
        out.writerow(["种子","场景","策略","完成数","耗时秒","累计等待车秒","能耗","受阻","批次动作"])
        for mode,rows in data.items():
            assert [(r["seed"],r["suite"]) for r in rows]==keys
            for r in rows:
                out.writerow([r["seed"],LABEL[r["suite"]],LABEL[mode],r["completed"],r["ticks"]/4,
                              r["waits"]/4,r["energy"],r["blocked"],r["decisions"].get("batch",{}).get("last","")])
    def group(mode,suite):
        return [r for r in data[mode] if suite=="all" or r["suite"]==suite]
    for suite in ("all",*SUITES):
        for mode in data:
            g = group(mode,suite)
            lines.append(f'|{LABEL[suite]}|{LABEL[mode]}|{sum(r["completed"] for r in g)}/{6*len(g)}|'
                         f'{mean(r["ticks"] for r in g)/4:.2f}|{mean(r["waits"] for r in g)/4:.2f}|'
                         f'{mean(r["energy"] for r in g):.2f}|{sum(r["blocked"] for r in g)}|')
    lines += ["","## 相同种子下的耗时差", "",
              "正数表示联合策略更快。按场景种子配对重采样 5000 次，报告均值的 95% 百分位区间。区间跨零时，暂不能确认提速。未做多重比较校正。","",
              "| 场景 | 对照 | 节省秒 | 节省比例 | 95% 区间（秒） | 快 / 平 / 慢 |",
              "|---|---|---:|---:|---|---|"]
    for suite in ("all",*SUITES):
        for mode in ("rules","fixed_rules","batch_only","constant","previous"):
            ref = group(mode,suite)
            d = [(a["ticks"]-b["ticks"])/4 for a,b in zip(ref,group("combined",suite))]
            lines.append(f'|{LABEL[suite]}|{LABEL[mode]}|{mean(d):.2f}|{mean(d)*400/mean(r["ticks"] for r in ref):.1f}%|'
                         f'{interval(d)}|{sum(x>0 for x in d)} / {d.count(0)} / {sum(x<0 for x in d)}|')
    lines += ["","[逐场明细](联合策略逐场对照.csv) · [算法与复现实验](技术与算法导读.md)",
              "", "仅覆盖四类模板的随机变体。行人按预设轨迹移动，遇车会停。耗时反映整批完工时间，不能单独证明避障能力或真实病区安全性。"]
    (DOCS/"联合调度独立测试.md").write_text("\n".join(lines)+"\n",encoding="utf8")


if __name__=="__main__":
    main()

