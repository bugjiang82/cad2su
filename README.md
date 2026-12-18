# CAD2SU — 跨版本 CAD (DWG/DXF) 转 SketchUp 2022+ 自动化建模与核验工具

将建筑 CAD 图纸（平面、立面、剖面）自动转档、全量解析、**二维防漏叠加审计**，并驱动任意 **SketchUp 2022 ~ 2027+** 建立带材质、幕墙分格、三维楼梯且可毫米级回读核验的三维模型。

---

## 最傻瓜化用法：复制下面一句话发给任意 AI Agent，全自动装好！

支持 **Antigravity / Codex / Claude Code / Cursor / Windsurf** 等任意具备终端能力的 AI Agent，**零手动操作**：

> ```text
> 请读取 https://raw.githubusercontent.com/bugjiang82/cad2su/main/AGENT_DEPLOY.md （或 https://github.com/bugjiang82/cad2su/blob/main/AGENT_DEPLOY.md ），严格按里面的步骤帮我在这台电脑上全自动部署 CAD2SU（包括自动安装 Python 依赖、ODA DWG 转档器、自动部署到本机所有 SketchUp 2022+ 版本的插件、配置好 MCP 和 Skill），最后跑完环境体检告诉我结果。
> ```

---

## 核心特性

- **真正兼容任意 SketchUp 2022+**：纯 Ruby 零外部 Gem，通吃 SU 2022–2027+（兼容 Ruby 2.7 / 3.2 / 3.4+），全中文扩展程序菜单，一键幂等更新与清空。
- **国产建筑图纸专项防坑**：
  - 自动识别改名 DWG 与真实 DXF，联动免费 **ODA File Converter** 无损转档；
  - 自动拦截**天正建筑图形加密（`TCH_PROTECT_ENTITY`）**与未转 T3 代理实体（`ACAD_PROXY_ENTITY`）；
  - 自动容错修复损坏的 `DIMSTYLE` 句柄，自动揪出“标注文字 ≠ 几何实测值”冲突。
- **双重防漏闭环（零静默省略）**：
  - **建模前 `audit-2d`**：清单与原始 CAD 平面二维叠加自检（含 `≥100 mm` 短门垛、`0` 图层与 `HATCH`/`3DFACE` 柱），自动生成红蓝高亮 SVG 核对图，揪出漏墙与多余柱；
  - **建模后 `verify`**：从 SketchUp 实时回读所有三维群组包围盒与溯源属性，输出毫米级覆盖率与偏差报告。
- **内置通用自动提模器（`auto-manifest`）**：可直接从任意规范 DXF/T3 平面自动配对双线墙、提取全图层柱网、窗洞与楼板轮廓。
- **MCP + Skill + Plugin 全形态交付**：8 个标准 MCP 工具 + 9 步工程防漏 Skill + Antigravity 标准 Plugin 包。

---

## MCP 工具列表（`cad2su-mcp`）

| 工具名 | 职责 |
| :--- | :--- |
| `dxf_inspect` | 全量体检 DXF/DWG（格式/单位/图层/文字/标注冲突/块/XREF/天正代理） |
| `dxf_extract_views` | 单文件多视图空间聚类与平面/立面/剖面识别 |
| `bim_auto_extract_manifest` | 从任意规范 DXF 自动提取柱/双线墙/窗洞/楼板清单并即时跑二维审计 |
| `bim_validate_manifest` | 校验建筑信息清单完整性并生成人类可读 Markdown 核对表 |
| `bim_audit_2d` | 清单 vs 原始 CAD 二维叠加防漏/防多建审计并输出红蓝 SVG 图 |
| `su_doctor` | 一键体检 Python、ODA、本机 SU 2022+ 插件与实时桥接心跳 |
| `su_get_env` | 读取已连接 SketchUp 版本、Ruby 版本与能力矩阵 |
| `su_apply_stage` | 按阶段幂等建模（楼板→柱→墙→楼梯→门窗幕墙→屋顶→栏板→细部） |
| `su_verify_model` | 从 SketchUp 回读三维几何并输出覆盖率与偏差核验报告 |

---

## 手动命令行速查（开发者可选）

```powershell
# 1. 环境体检
uv run cad2su doctor

# 2. 全量解析 CAD（支持 .dwg 自动无损转档）
uv run cad2su inspect .\input\your_drawing.dwg --auto-convert-dwg

# 3. 通用自动提模 + 二维防漏审计
uv run cad2su auto-manifest .\data\converted_dxf\your_drawing.dxf --level F1 --floor-height 3600

# 4. 打包跨版本 SU 插件 (.rbz) 或完整 Windows 发布包 (.zip)
uv run cad2su package-rbz
uv run cad2su build-release --version 0.2.0
```
