"""Approval cards in the reader's language, translated when they are shown (F3 #25: cards stayed English in a Chinese
chat). Simplified Chinese first; the language is each person's, under Settings → Display.

The gate, the forecast and the runtime write every card in English, and the record keeps it so; nothing here changes
what they write or what a person approves. A line is matched whole against the patterns written for it, else cut at
"; " into parts, each matched whole (a drive's move, a ramp, what the run leaves on...); a part with no pattern keeps
its English, whole (a half-turned sentence reads worse than either). Names, numbers, units and values are copied,
never translated: a line whose numbers, instrument keys or signs (→ < > |) don't all come through is shown in English,
so a translation can never change what a card says will happen."""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List, Optional, Pattern, Sequence, Tuple

Rule = Tuple[Pattern[str], str]
LANGUAGES = {"zh-Hans": "简体中文"}

_NUMBER = re.compile(r"\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
_KEY = re.compile(r"\b[A-Za-z_][\w-]*\.[A-Za-z_]\w*\b")      # instrument.parameter
_SIGNS = "→<>≤≥=±|…"
_FILL = re.compile(r"\{([tl]?)(\d+)\}")


def _rules(pairs: Sequence[Tuple[str, str]]) -> List[Rule]:
    return [(re.compile(r"^(?:%s)$" % p, re.S), t) for p, t in pairs]


# ------------------------------------------------------------------ Simplified Chinese
_K = r"([A-Za-z_][\w-]*\.\w+)"   # an instrument's parameter, instr.param
# {1}: the group as written; {t1}: the group as a part of its own (translated); {l1}: a list ("a, b and c")
_ZH_TITLES = _rules([
    (r"Approve drive change on (\S+)\?", "批准 {1} 的驱动变更？"),
    (r"Undo: Approve drive change on (\S+)\?", "撤销：批准 {1} 的驱动变更？"),
    (r"Change a setting on (\S+)\?", "更改 {1} 的设置？"),
    (r"Run plan (\S+): (.+)", "运行计划 {1}：{t2}"),
    (r"Run the queue: (.+)", "运行队列：{t1}"),
    (r"Send raw command\?", "发送原始命令？"),
    (r"Connect Kelvin to (\S+) again\?", "让 Kelvin 重新连接 {1}？"),
    (r"Try a card on (\S+)\?", "在 {1} 上试用仪器卡？"),
    (r"Install on this computer\?", "在这台电脑上安装？"),
    (r"Install on this computer for (.+)\?", "在这台电脑上为 {1} 安装？"),
    (r"Run a command on (\S+) over SSH\?", "通过 SSH 在 {1} 上运行命令？"),
    (r"Run code on the board at (\S+)\?", "在 {1} 的板卡上运行代码？"),
    (r"Remove an instrument environment\?", "删除一个仪器环境？"),
    (r"Add (\S+) to the lab\?", "将 {1} 加入实验室？"),
    (r"Let Claude use this computer's screen, mouse and keyboard\?", "让 Claude 使用这台电脑的屏幕、鼠标和键盘？"),
    (r"([A-Za-z_][\w-]*): (.+)\?", "{1}：{2}？"),   # an instrument's action, as its card names it
])

_ZH_LINES = _rules([
    (r"If an item fails, the queue goes on to the next \(on a failure: continue\); a stop, a guard trip or an "
     r"interlock still pauses it", "若某项失败，队列会继续下一项（失败时：继续）；停止、保护跳闸或联锁仍会让它暂停"),
    (r"This approval covers every item now waiting; anything outside these ranges asks again\.",
     "此批准涵盖队列中现在等待的每一项；超出这些范围的操作会再次询问。"),
    (r"While an instrument has an alarm nobody has said Got it to \(a guard's trip, an interlock, a wait that gave "
     r"up, a watch that acted\), this approval doesn't cover its changes: each asks a person first",
     "某台仪器有尚未确认（Got it）的警报时（保护跳闸、联锁、放弃的等待、已动作的监视），此批准不涵盖它的变更：每一项都会先询问人"),
    (r"You turned Kelvin's connection to it off in the Lab panel\. Connected again, Kelvin reads it; its outputs "
     r"stay as they are, and output changes still ask you as usual\.",
     "你在实验室面板里关闭了 Kelvin 与它的连接。重新连接后，Kelvin 会读取它；它的输出保持原样，输出变更仍会照常询问你。"),
])

_ZH_PARTS = _rules([
    # a run's or a queue's size and time (a card's title)
    (r"(\d+) points(.*)", "{1} 个点{t2}"),
    (r"(\d+) scans? and (\d+) steps?(.*)", "{1} 次扫描和 {2} 个步骤{t3}"),
    (r"(\d+) scans?(.*)", "{1} 次扫描{t2}"),
    (r"measures every (.+?) while (\S+) ramps to (.+) \((.+?)\)(.*)", "在 {2} 变化到 {t3} 期间每 {1} 测量一次（{t4}）{t5}"),
    (r"~(\d+) points", "约 {1} 个点"),
    (r"as many as it takes", "点数视需要而定"),
    (r", at least ~(.+)", "，至少约 {1}"),
    (r", ~(.+)", "，约 {1}"),
    (r", time not known", "，时间未知"),
    (r"", ""),
    # a drive's move, and how it moves
    (_K + r": (.+?) → (.+?)\. Its card is a draft no one has reviewed yet, so Kelvin can't be sure this only "
     r"configures the instrument",
     "{1}：{2} → {3}。它的仪器卡是没人审核过的草稿，所以 Kelvin 无法确定这只是在配置仪器"),
    # a move with its risk on the card's first line (gate.brief_card): "smu.V 0 V → 3 V: reaches the sample, ..."
    (_K + r" ([^:→]+?) → ([^:→]+?): (.+)", "{1}：{2} → {3}：{t4}"),
    (_K + r" (.+?) → (.+)", "{1}：{2} → {3}"),
    (_K + r": now (.+?), plan uses (.+?), toward its safe value", "{1}：现为 {2}，计划用到 {3}，朝向其安全值"),
    # the envelope named with who set it and when (gate.envelope_by): its own words were left in English
    (_K + r": now (.+?), plan uses (.+?), inside the project envelope: the ranges this project lets go ahead without "
     r"asking, set by (.+?) on (\d{1,2} \w{3} \d{4})",
     "{1}：现为 {2}，计划用到 {3}，在项目允许范围内（该项目无需询问即可进行的范围，由 {4} 于 {5} 设定）"),
    (_K + r": now (.+?), plan uses (.+?), inside the project envelope: the ranges this project lets go ahead without "
     r"asking, set by (.+)", "{1}：现为 {2}，计划用到 {3}，在项目允许范围内（该项目无需询问即可进行的范围，由 {4} 设定）"),
    (_K + r": now (.+?), plan uses (.+?), inside the project envelope: the ranges this project lets go ahead without "
     r"asking, who set it isn't recorded( on (.+))?",
     "{1}：现为 {2}，计划用到 {3}，在项目允许范围内（该项目无需询问即可进行的范围，设定者未记录）"),
    (_K + r": now (.+?), plan uses (.+?), inside the project envelope: the ranges this project lets go ahead without "
     r"asking", "{1}：现为 {2}，计划用到 {3}，在项目允许范围内（该项目无需询问即可进行的范围）"),
    (_K + r": now (.+?), plan uses (.+?), inside the project envelope", "{1}：现为 {2}，计划用到 {3}，在项目允许范围内"),
    (_K + r": now (.+?), plan uses (.+)", "{1}：现为 {2}，计划用到 {3}"),
    (r"ramp (\S+) (\S+)/s \(~(.+)\)", "斜坡速率 {1} {2}/s（约 {3}）"),
    (r"ramp (\S+) (\S+)/s", "斜坡速率 {1} {2}/s"),
    (r"~(\d[\d.]* (?:s|min|h))", "约 {1}"),
    (r"at its own rate \(its card gives no rate Kelvin can read\)(.*)", "按仪器自身的速率（它的仪器卡没有给出 Kelvin 能读取的速率）{t1}"),
    (r"at its own rate \((\S+) reads (.+)\)", "按仪器自身的速率（{1} 读数为 {2}）"),
    (r"at (.+?) \((\S+), read now\)(.*)", "速率 {1}（{2}，当前读数）{t3}"),
    (r"at (.+?) \((.+) sets (\S+)\)(.*)", "速率 {1}（由{t2}设定 {3}）{t4}"),
    (r"the plan", "计划"),
    (r"the queue", "队列"),
    (r"stops if (.+)", "若 {t1} 则停止"),
    (r"(\|\S+\| > .+?) or (.+)", "{t1} 或 {t2}"),
    (r"(\|\S+\| > [^(]+?) \((the lab's|the mounted device's) guard, (" + _K + r" .+? is above it, so the guard stops "
     r"the run first), (.+)\)", "{1}（{t2}保护，{t3}，{t5}）"),   # {4}: the key inside {3}
    (r"(\|\S+\| > [^(]+?) \((the lab's|the mounted device's) guard, (" + _K + r" .+? is above it, so the guard stops "
     r"the run first)\)", "{1}（{t2}保护，{t3}）"),
    # a compliance far above the guard (gate's notes): only the guard keeps the current down
    (r"(\|\S+\| > [^(]+?) \((the lab's|the mounted device's) guard, " + _K + r" is (.+?) now, (\S+) times it: "
     r"only this guard keeps the current down, not the source(, now .+)?\)",
     "{1}（{t2}保护，{3} 当前为 {4}，是它的 {5} 倍：限制电流的只有这个保护，而不是源{t6}）"),
    (r", now (.+)", "，当前 {1}"),
    (r"(\|\S+\| > [^(]+?) \((the lab's|the mounted device's) guard, (now .+)\)", "{1}（{t2}保护，{t3}）"),
    (r"(\|\S+\| > [^(]+?) \((the lab's|the mounted device's) guard\)", "{1}（{t2}保护）"),
    (_K + r" (.+?) is above it, so the guard stops the run first", "{1} 的 {2} 高于它，所以保护会先停止运行"),
    (r"the lab's", "实验室的"),
    (r"the mounted device's", "所装器件的"),
    (r"now (.+?), past it", "当前 {1}，已超过"),
    (r"now (.+)", "当前 {1}"),
    (r"(\|\S+\| > [^(]+?) \(now (.+?), past it\)", "{1}（当前 {2}，已超过）"),
    (r"(\|\S+\| > [^(]+?) \(now (.+?)\)", "{1}（当前 {2}）"),
    # a level whose output is off, and what a set point sets off (gate.trips)
    (_K + r" is (.+?), so " + _K + r" won't reach the sample", "{1} 为 {2}，所以 {3} 不会作用到样品上"),
    (r"reaches the sample, as " + _K + r" is (.+)", "会作用到样品上，因为 {1} 为 {2}"),
    # a card's risk named on its first line (gate.RISKS)
    (r"foreseen to stop early", "预计会提前停止"), (r"an alarm is open", "有未确认的警报"),
    (r"hands are on the sample", "有人正在操作样品"), (r"auto mode doesn't cover it", "自动模式不涵盖它"),
    (r"under an interlock", "受联锁约束"),
    (r"past the gate, where Kelvin can't check it", "绕过安全闸门，Kelvin 无法检查"),
    (r"beyond its limits", "超出其限值"), (r"outside the project envelope", "超出项目允许范围"),
    (r"it will be refused", "它会被拒绝"),
    (r"a change to the procedure", "偏离规程"), (r"won't reach the sample", "不会作用到样品上"),
    (r"reaches the sample", "会作用到样品上"), (r"left away from safe", "停留在非安全值"),
    (r"held on a stop", "停止时保持原位"), (r"not approved by Kelvin", "未经 Kelvin 批准"),
    (r"Kelvin isn't sure of it", "Kelvin 对此不确定"), (r"only a guard limits the current", "只有保护在限制电流"),
    (_K + r" is (.+?), so nothing brings (\w+) \((.+?)\) to (.+?): Kelvin sets " + _K + r" back to where (\w+) is at "
     r"once \(switch " + _K + r" on first, or set both in one plan's setup\)",
     "{1} 为 {2}，所以没有什么能把 {3}（{4}）带到 {5}：Kelvin 会立即把 {6} 设回 {7} 现在的值（先打开 {8}，或在同一个计划的"
     "准备步骤中同时设置两者）"),
    (_K + r": (at .+)", "{1}：{t2}"),
    (_K + r": (stops if .+)", "{1}：{t2}"),   # the guard of a level a switch lets reach the sample (gate._reach_lines)
    (r"Foreseen to stop early: " + _K + r": (.+)", "预计会提前停止：{1}：{t2}"),
    (_K + r" is held where it is on a stop \(safe_actions\), not ramped back to safe",
     "{1} 在停止时保持原位（safe_actions），不会斜坡回到安全值"),
    (r"at ([^(]+?) \(([^()]+)\), " + _K + r"'s guard \((.+)\) fails while " + _K + r" is (.+)",
     "在 {1}（{t2}）时，{3} 的保护（{4}）不再满足，而 {5} 为 {t6}"),
    (r"at (.+?), " + _K + r"'s guard \((.+)\) fails while " + _K + r" is (.+)",
     "在 {1} 时，{2} 的保护（{3}）不再满足，而 {4} 为 {t5}"),
    (r"point (\d+) of (\d+), so (\d+) comes? before it", "共 {2} 个点中的第 {1} 个，之前有 {3} 个"),
    (r"the first of its (\d+) points", "它 {1} 个点中的第一个"),
    (r"as it sets up, before its first point", "准备时，在第一个点之前"),
    # a compliance no higher than a guard, a move back to where a drive tripped, what an excitation drives
    (_K + r" at (.+?), no higher than the guard's (.+?), holds " + _K + r" there: a reading at (.+) trips the guard "
     r"too", "{1} 为 {2}，不高于保护的 {3}，会把 {4} 限在那里：读数达到 {5} 也会触发保护"),
    (_K + r" set to (.+?) by the run, no higher than the guard's (.+?), holds " + _K + r" there: a reading at (.+) "
     r"trips the guard too", "{1} 由运行设为 {2}，不高于保护的 {3}，会把 {4} 限在那里：读数达到 {5} 也会触发保护"),
    (_K + r" (.+?) is at or past (.+?), where it tripped its guard at (\S+(?: \S+)?) \((.+)\): it would go through "
     r"there again",
     "{1} {2} 达到或超过 {3}，即它在 {4} 触发保护之处（{5}）：会再次经过那里"),
    (r"it goes back to where " + _K + r" tripped its guard, which a person approves", "它会回到 {1} 触发保护之处，须由人批准"),
    (r"through the measurement chain on record, that is (.+?) rms through the sample \((.+)\)",
     "按记录的测量链，这相当于流过样品的 {1} rms（{t2}）"),
    (_K + r" = (.+?) through (.+?) = (.+)", "{1} = {2}，经 {3} 后 = {4}"),
    # what would leave a run's readings empty or lagging, and a set point elsewhere on its way
    (r"the measurement chain's excitation, " + _K + r", is (.+?) and the plan doesn't set it, so what the run reads "
     r"through it is noise alone: set it in the plan's setup",
     "测量链的激励 {1} 为 {2}，而计划没有设置它，所以运行通过它读到的只是噪声：请在计划的准备步骤中设置它"),
    (r"the measurement chain's excitation, " + _K + r", is (.+?) in the plan's setup, so what the run reads through "
     r"it is noise alone: set it in the plan's setup",
     "测量链的激励 {1} 在计划的准备步骤中为 {2}，所以运行通过它读到的只是噪声：请在计划的准备步骤中设置它"),
    (r"(.+) is under 5 × " + _K + r" \(5 × (.+?) = (.+?)\): each reading still lags the step before it",
     "{t1} 小于 5 × {2}（5 × {3} = {4}）：每个读数仍滞后于前一步"),
    (r"settle ≥ (.+)", "稳定时间 ≥ {1}"),
    (r"settle (\S+ s)", "稳定时间 {1}"),
    (r"the shortest settle, (.+),", "最短的稳定时间 {1}"),
    (r"the wait after each step \(settle and stabilize\), (.+),", "每步之后的等待（稳定时间与 stabilize）{1}"),
    (r"Meanwhile, outside this run: (.+)", "与此同时，在这次运行之外：{t1}"),
    (_K + r" is still on its way to (.+?), its safe value \(" + _K + r" (.+) now\)",
     "{1} 仍在去往 {2}（其安全值）的途中（{3} 当前 {4}）"),
    (_K + r" is still on its way to (.+?) \(" + _K + r" (.+) now\)", "{1} 仍在去往 {2} 的途中（{3} 当前 {4}）"),
    (r"away from safe in the run", "运行中偏离安全值"),
    (r"at (.+?), the lab watch on " + _K + r" \(above (.+?)\) (.+)", "在 {1} 时，实验室对 {2} 的监视（高于 {3}）会{t4}"),
    (r"at (.+?), the lab watch on " + _K + r" \(below (.+?)\) (.+)", "在 {1} 时，实验室对 {2} 的监视（低于 {3}）会{t4}"),
    (r"raises an alarm", "报警"),
    (r"sets (.+) and stops (the run|this change)", "设 {l1}，并停止{t2}"),
    (r"sets (.+)", "设 {l1}"),
    (r"stops (the run|this change)", "停止{t1}"),
    (r"the run", "运行"),
    (r"this change", "这次变更"),
    (r"Undo of this chat's change at (\S+): " + _K + r" (.+?) → (.+)", "撤销本对话在 {1} 的变更：{2} {3} → {4}"),
    (r"interlock: needs (.+) \(now (.+)\)", "联锁：需要 {1}（当前 {2}）"),
    # Kelvin's own terms in people's words here too (words.PLAIN): "（safe_actions）" reached Wei's cards
    (r"held where it is on a stop \(safe_actions\)", "停止时保持原位，按实验室配置"),
    (r"its interlock needs (.+), which doesn't hold now(.*): an item before it works on that, and it is checked "
     r"again before (\S+) moves \(if it still doesn't hold, the queue pauses there\)",
     "它的联锁需要 {1}，目前不满足{2}：前面的条目会处理这一点，{3} 变化前会再检查一次（若仍不满足，队列会在那里暂停）"),
    (r"it applies (.+)", "它会施加 {l1}"),
    (r"(\S+) \((.+), its safe value, as (\S+) goes on, then as its own line says\)",
     "{1}（{3} 打开时为 {2}，其安全值；之后按它自己那一行）"),
    (r"(\S+) \(as its own line says\)", "{1}（按它自己那一行）"),
    (r"(\S+) at (.+) \(its safe value, set first\)", "{1} 为 {2}（其安全值，先设好）"),
    (_K + r" is (.+?), so (.+) reach(?:es)? the sample", "{1} 为 {2}，所以 {l3} 会作用到样品上"),
    (r"(\S+) at (.+) \(as it is now\)", "{1} 为 {2}（保持现在的值）"),
    # who may approve, and why Kelvin asks; the project envelope by its name, never "project demo" (Mei, F294)
    (r"switching " + _K + r" (.+?) applies (.+), outside the project envelope \((.+), project ([^()]+)\)"
     r"(, so a person approves it)?", "把 {1} 切换为 {2} 会施加 {3}，超出项目“{5}”无需询问即可进行的范围（{4}）{t6}"),
    (r"outside the project envelope \((.+), project ([^()]+)\)(, so a person approves it)?",
     "超出项目“{2}”无需询问即可进行的范围（{1}）{t3}"),
    (r"the project envelope \(([^()]+)\) doesn't cover " + _K + r"(, so a person approves it)?",
     "项目“{1}”无需询问即可进行的范围不包括 {2}{t3}"),
    (r", so a person approves it", "，所以须由人批准"),
    (r"Kelvin isn't sure about (\S+): (.+), so even a change toward its safe value \((.+)\) asks",
     "Kelvin 对 {1} 没有把握：{t2}，所以即使朝其安全值（{3}）的变更也要询问"),
    (r"Kelvin isn't sure about (\S+): (.+)", "Kelvin 对 {1} 没有把握：{t2}"),
    (r"(.+), so even a change toward its safe value \((.+)\) asks", "{t1}，所以即使朝其安全值（{2}）的变更也要询问"),
    (r"its card is a draft that nobody has checked against the instrument", "它的仪器卡是草稿，还没有人对照仪器检查过"),
    (r"Kelvin added it to the lab itself, and its limits are the maker's: nobody has reviewed them for this setup",
     "它是 Kelvin 自己加入实验室的，限值是厂家的：还没有人针对这套装置审核过"),
    (r"Auto mode does not cover this: (.+)", "自动模式不涵盖此项：{t1}"),
    (r"it sets off what is listed above", "它会触发上面列出的保护或监视"),
    (r"it sets off a guard or watch this card lists", "它会触发此卡片列出的保护或监视"),
    (r"it undoes an earlier change, which a person approves", "它撤销之前的一次变更，须由人批准"),
    (r"Not approved by Kelvin itself: (.+)", "Kelvin 不会自行批准：{t1}"),
    # what the run leaves, and what its time doesn't count
    (r"At the end it leaves (.+)", "结束时保持：{l1}"),
    (r"back at safe: (.+)", "回到安全值：{l1}"),
    (r"At the end everything it changed is back at safe: (.+)", "结束时，改动过的都回到安全值：{l1}"),
    (r"as before (the plan|the queue), still on: (.+)", "与{t1}开始前一样，仍开着：{l2}"),
    (r"At the end it runs (\S+) \((.+)\)", "结束时运行 {1}（{2}）"),
    (r"then it runs (\S+) \((.+)\)", "然后运行 {1}（{2}）"),
    (r"Not in the ~(.+?): (.+)", "约 {1} 中未计入：{t2}"),
    (r"Not in its time: (.+)", "时长中未计入：{t1}"),
    (r"(\S+)'s ramp \((.+)\)", "{1} 的斜坡（{t2}）"),
    (r"its card gives no rate Kelvin can read", "它的仪器卡没有给出 Kelvin 能读取的速率"),
    (r"the time reading (.+) takes", "读取 {l1} 所需的时间"),
    (r"(\S+) is (.+?), and (the plan|the queue) doesn't switch it on: (.+) won't reach the sample",
     "{1} 为 {2}，而{t3}不会打开它：{l4} 不会作用到样品上"),
    (r"At the start: (\S+) \((.+)\), which drives the sample", "开始时：{1}（{2}），它会驱动样品"),
    (r"At the end: (\S+) \((.+)\), which drives the sample", "结束时：{1}（{2}），它会驱动样品"),
    (r"At every point, after settling: (.+), which drive the sample", "每个点稳定之后：{l1}，它们会驱动样品"),
    (r"(\S+) sends (.+), which drives the sample", "{1} 发送 {2}，这会驱动样品"),
    # raw commands, switching on, adding an instrument
    (r"(\S+): ('.*') is not on the \(draft\) card, so it can't be classified", "{1}：{2} 不在（草稿）仪器卡上，无法判断它的作用"),
    (r"(\S+): ('.*') is not on its card, so Kelvin can't tell what it does", "{1}：{2} 不在它的仪器卡上，Kelvin 无法判断它的作用"),
    (r"(\S+) has drives that reach the sample \((.+)\)", "{1} 有会作用到样品的驱动（{2}）"),
    (r"Kelvin needs it: (.+)", "Kelvin 需要它：{1}"),
    (r"Every output change on it still asks you until you review its limits\.", "在你审核它的限值之前，它的每次输出变更仍会询问你。"),
    # the calibration on record (profiles.py)
    (r"Calibration out of date: (\S+) was due (\S+) \(certificate (.+)\)", "校准已过期：{1} 应于 {2} 前校准（证书 {3}）"),
    (r"Calibration out of date: (\S+) was due (\S+)", "校准已过期：{1} 应于 {2} 前校准"),
    (r"Calibration on record is for serial (.+); (\S+) reports serial (.+)", "记录中的校准针对序列号 {1}；{2} 报告的序列号为 {3}"),
    # a ramp's legs ("2 K at 10 K/min, then 300 K")
    (r"([-+\d.]\S* \S+(?: at [-+\d.]\S* \S+)?), then (.+)", "{t1}，然后 {t2}"),
    (r"([-+\d.]\S* \S+) at ([-+\d.]\S* \S+)", "{1}（速率 {2}）"),
])

_ZH_WHERE = {"SIMULATOR": "模拟器", "REAL HARDWARE": "真实硬件"}

LANGS: Dict[str, Dict[str, Any]] = {
    "zh-Hans": {"titles": _ZH_TITLES, "lines": _ZH_LINES, "parts": _ZH_PARTS, "where": _ZH_WHERE, "sep": "；",
                "list": ("、", " 和 ")},
}


# ------------------------------------------------------------------ translating

def _kept(english: str, shown: str) -> bool:
    """Does the translation say every number, instrument key and sign the English says (as many times)?"""
    if Counter(_NUMBER.findall(shown)) & Counter(_NUMBER.findall(english)) != Counter(_NUMBER.findall(english)):
        return False
    if any(k not in shown for k in _KEY.findall(english)):
        return False
    return all(shown.count(c) >= english.count(c) for c in _SIGNS)


def _part(text: str, lang: Dict[str, Any], depth: int = 0) -> str:
    """One part of a line, matched whole; else its English, as it is."""
    if depth < 6:
        for pattern, template in lang["parts"]:
            m = pattern.match(text)
            if m:
                return _fill(template, m, lang, depth + 1)
    return text


def _items(text: str) -> List[str]:
    """ "a, b (c, d) and e" as its items, a, b (c, d) and e: never cut inside brackets."""
    out, depth, start, i = [], 0, 0, 0
    while i < len(text):
        c = text[i]
        depth += c in "([" and 1 or (-1 if c in ")]" and depth else 0)
        sep = 2 if text.startswith(", ", i) else 5 if text.startswith(" and ", i) else 0
        if sep and not depth:
            out.append(text[start:i])
            start = i = i + sep
            continue
        i += 1
    return [s for s in out + [text[start:]] if s]


def _list(text: str, lang: Dict[str, Any], depth: int) -> str:
    """ "a, b and c", each item a part: "a、b 和 c"."""
    items = _items(text)
    comma, last = lang["list"]
    shown = [_part(i, lang, depth) for i in items]
    return comma.join(shown[:-1]) + last + shown[-1] if len(shown) > 1 else (shown[0] if shown else "")


def _fill(template: str, m: "re.Match[str]", lang: Dict[str, Any], depth: int) -> str:
    def one(f: "re.Match[str]") -> str:
        group = m.group(int(f.group(2))) or ""
        if f.group(1) == "t":
            return _part(group, lang, depth)
        if f.group(1) == "l":
            return _list(group, lang, depth)
        return group
    return _FILL.sub(one, template)


def line(text: str, language: str, title: bool = False) -> str:
    """One line of a card (or its title) in that language: the English when it has no translation, or when the
    translation would lose a number, an instrument key or a sign."""
    lang = LANGS.get(language)
    text = str(text)
    if lang is None or not text.strip():
        return text
    shown = None
    for pattern, template in (lang["titles"] if title else []) + lang["lines"]:
        m = pattern.match(text)
        if m:
            shown = _fill(template, m, lang, 1)
            break
    if shown is None:
        shown = lang["sep"].join(_part(p, lang) for p in text.split("; "))
    return shown if _kept(text, shown) else text


def card(title: str, items: Sequence[Any], where: Optional[str], language: str) -> Dict[str, Any]:
    """A card as a person reads it in their language: title, lines, where it acts (SIMULATOR or REAL HARDWARE), and
    how many lines stay in English. An unknown language: the card as written."""
    lang = LANGS.get(language)
    if lang is None:
        return {"title": title, "items": [str(i) for i in items], "where": where, "language": "", "english": 0}
    shown_title = line(title, language, title=True)
    shown_items = [line(str(i), language) for i in items]
    english = sum(1 for a, b in zip([title] + [str(i) for i in items], [shown_title] + shown_items) if a == b)
    return {"title": shown_title, "items": shown_items, "where": lang["where"].get(where or "", where),
            "language": language, "english": english}


def shown(request: Dict[str, Any], language: str) -> Dict[str, Any]:
    """A pending or answered request as the portal and phones get it, with its translation beside the English
    ("shown") when the person reads cards in another language."""
    if language not in LANGS or not isinstance(request, dict):
        return request
    return dict(request, shown=card(str(request.get("title") or ""), request.get("items") or [],
                                    request.get("where"), language))
