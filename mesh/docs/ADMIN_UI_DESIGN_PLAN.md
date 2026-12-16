# Mesh 后台 UI 设计计划（skill 流程）

依据：`frontend-design`（Anthropic）+ `minimalist-ui`（Taste classics）  
对象：`/admin/issues` 及共用侧栏壳  
日期：2026-12-10

## 题材（先定再画）

| 项 | 内容 |
|----|------|
| 产品 | GeekPark Mesh 周报生产后台 |
| 用户 | 编辑 / Owner |
| 主任务 | 建期、改素材、上线 |
| 视觉母题 | 新闻编辑台 / 文档工作台（editorial desk），不是营销落地页 |

## Token

**Color（稀缺上色；大面积禁品牌色铺底 —— minimalist §4/§2）**

| 名 | Hex | 用途 |
|----|-----|------|
| Canvas | `#FFFFFF` | 主工作区 |
| Rail | `#F7F6F3` | 侧栏（暖骨色，非 Anthropic `#F4F1EA`） |
| Ink | `#2F3437` | 正文 |
| Muted | `#787774` | 次要 |
| Line | `#EAEAEA` | 结构线 |
| Forest | `#14382F` | 仅主按钮 / logo 邻近 |
| Tag green bg/fg | `#EDF3EC` / `#346538` | 已上线 |
| Tag yellow bg/fg | `#FBF3DB` / `#956400` | 草稿 |
| Tag red bg/fg | `#FDEBEC` / `#9F2F2D` | 危险 |

**Type**

- UI：`Geist Sans` + `Noto Sans SC`
- 唯一记忆点：页标题用 `Newsreader`（周报/编辑台题材）
- 元数据：`JetBrains Mono`

**Layout**

```
+--------+----------------------------------+
| brand  |  各期（serif）                    |
| 制作…  |  说明一句                         |
| 触达…  |  +--------+  +--------+           |
| 质量…  |  | 新建   |  | 提示   |  bento    |
| 系统…  |  +--------+  +--------+           |
| who    |  期列表（flat border panel）       |
+--------+----------------------------------+
```

左对齐；侧栏不灌深绿；主区白底文档感。

## Principles

1. 题材驱动：周报编辑台，不是通用 Dashboard。
2. 大胆只用一处：Newsreader 标题；其余安静。
3. 动效只响应操作 + 列表一次入场；禁止 WebGL / 酸绿光 / 数字条。
4. 边框 `1px #EAEAEA`；阴影透明度 ≤ 0.04；圆角 ≤ 12px；大容器禁 pill。

## 对照 AI 默认簇（frontend-design）自检

| 簇 | 本计划 |
|----|--------|
| 奶油底 + 衬线 + 陶土橙 | 白底；衬线仅 H1；点缀用 Mesh 墨绿非陶土 |
| 近黑 + 酸绿 | 不做 |
| 报纸零圆角密栏 | 不做 |
| 同质圆角卡片阴影套件 | flat border，几乎无影 |
| ALL-CAPS eyebrow / 中点串 | 中文分组名，无 eyebrow |

## 变更相对上一版

- 去掉深绿侧栏大色块（违反 minimalist「大面积品牌色」禁令）
- 去掉 Manrope+绿面板「假 Linear」
- 按 minimalist 暖单色 + pastel tags + Geist/Newsreader 落地
