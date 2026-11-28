# mini-SWE-agent 概览

- mini-SWE-agent 实现了一个 AI 软件工程智能体，用于解决 GitHub issue 及类似的编程挑战
- 本项目的理念是编写最简单、最小、最易读的智能体。

项目结构如下

```bash
minisweagent/__init__  # 所有基类的协议/接口
minisweagent/agents  # 智能体控制流与循环
minisweagent/environments  # 执行智能体动作
minisweagent/models  # 语言模型接口
minisweagent/run  # 作为入口的运行脚本
```

- 本项目拥抱多态：每个类都应保持简单，同时我们会提供多种替代实现
- 每个用例都应从运行脚本开始，由脚本选择要运行的智能体、环境和模型类

# 代码风格指南

1. 目标 Python 3.10 或更高版本
2. 使用带类型注解的 Python。用 `list` 而不是 `List`。
3. 用 `pathlib` 而不是 `os.path`。优先使用 `Path.read_text()`，而不是 `with ...open()` 结构。
4. 用 `typer` 添加接口
5. 尽量少写代码注释，只在逻辑特别有挑战性的地方标注
6. 除非明确要求，否则不要向 README 追加内容
7. 用 `jinja` 格式化模板
8. 用 `dataclass` 保存配置
9. 除非明确要求，否则不要捕获异常。
10. 编写简洁、短小、最少的代码。
11. 大多数情况下，避免为了传给函数而先初始化变量，直接把表达式传给函数。
12. 不是每个异常都需要捕获。异常是向用户暴露问题的好方式。
13. 本仓库推崇最少的代码。尽量保持简洁。

以下是规则 11 的示例：

```python
# 不好
a = func()
Class(a)

# 好
Class(func())
```

## 测试风格

1. 使用 `pytest`，不要用 `unittest`。
2. <IMPORTANT>除非明确要求，否则不要 mock/patch 任何内容</IMPORTANT>
3. 避免写琐碎的测试。每个测试至少应覆盖一个、最好多个失败点
4. 避免把代码拆成多行，例如：`a=func()\n assert a=b`。应直接写成 `assert func() == b`
5. `pytest.mark.parametrize` 的第一个参数应是元组（不是字符串！不是列表！），第二个参数必须是列表（不是元组！）。

以下是规则 4 的示例：

```python
# 不好
result = func()
assert result == b

# 好
assert func() == b
```

# 提交信息

提交信息使用以下格式：

- `ci: description` 用于所有测试相关改动，以及 GitHub workflow 等改动
- `dev: description` 用于开发相关改动，包括 cursor 或 claude 规则更新
- `fix(component): description` 用于缺陷修复
- `feat(component): description` 用于新功能
- `enh(component): description` 用于增强
- `docs: description` 用于文档
- `ref(component): description` 用于重构
- `chore: description` 用于维护任务（pre-commit 钩子、导入等）

通常，描述应聚焦改动的意图，而不是实现细节。

## 风格说明

<IMPORTANT>提交信息或 trailer 中**不要**添加 "Co-authored-by: Cursor" 行。</IMPORTANT>

## 审查

准备提交信息时，标出提交前应解决的关键问题。不要标出风格问题或细微改动。

标出以下问题：

- 任何可能以非预期方式抛出未处理异常的地方
- 任何看起来逻辑错误或不一致的地方
- 对协议/接口的破坏性改动，且没有相应更新实现

将以下风格问题标为次要：

- 导入语句不在文件顶部

## 组件

在 `fix`、`feat`、`enh` 和 `ref` 提交中，使用以下括号内的组件名：

- `models` - 模型接口的改动（litellm、anthropic、openai、portkey、openrouter）
- `agents` - 智能体类的改动（default、interactive、multimodal）
- `env` - 环境的改动（docker、local、singularity、bubblewrap、swerex）
- `config` - 配置文件或配置处理的改动
- `run` - 运行脚本的改动（mini、hello_world）
- `benchmarks` - 基准测试运行器的改动（swebench、inspector）
- `cli` - CLI 参数处理的改动
- `deps` - 依赖更新
