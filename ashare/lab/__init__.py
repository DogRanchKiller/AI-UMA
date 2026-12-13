"""离线模型研究。各阶段共享同日特征及已实现结果，不操作模拟账户。"""


def stage_text(stage):
    lines = []
    for line in stage['lines']:
        if lines and lines[-1] and line and not (lines[-1].endswith('|') and line.startswith('|')):
            lines.append('')
        lines.append(line)
    return '\n'.join(lines)
