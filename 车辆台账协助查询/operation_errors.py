"""只向界面公开预定提示，不用底层异常文字或文件路径组成提示。"""
from enum import Enum


class Issue(Enum):
    INPUT_MISSING = "找不到输入工作簿。请点「选择…」从本机重新选一次文件。"
    INPUT_FORMAT = "输入必须是 Excel 的 .xlsx 工作簿。请在 Excel 中另存为 .xlsx 后重选，不能只改扩展名。"
    INPUT_READ = "读取不了输入工作簿。请先确认文件已下载到本机、关闭占用它的程序，再重选。"
    INPUT_CHANGED = "载入期间输入工作簿发生了变化。请在 Excel 中保存并关闭，再重新打开批次。"
    OUTPUT_FORMAT = "输出文件名请以 .xlsx 结尾，并保存在已有文件夹中。"
    OUTPUT_SAME = "输出不能覆盖输入工作簿。请选不同位置或为输出另起一个文件名。"
    OUTPUT_FOLDER = "输出目录不存在、路径不可用或选中了文件夹。请选择能写入的已有文件夹并填写文件名。"
    OUTPUT_BUSY = "此次输出未写入，进度仍保留。请关闭已打开的结果表、检查目录权限，然后再次点「导出 Excel」。"
    OUTPUT_EXISTS = "输出文件已存在，原文件没有覆盖。请再点一次「导出 Excel」，程序会选新的文件名。"
    OUTPUT_LIMIT = "同名输出已太多。可先关闭程序，再重新打开原表续跑，改用不同的输出文件名。"
    OUTPUT_SPACE = "磁盘空间不足，Excel 尚未写入；进度仍保留。腾出空间后再点「导出 Excel」。"
    CHECKPOINT_BUSY = "这个批次已在本机另一个工具窗口打开。请在旧窗口暂停并保存（如有需要），关闭旧窗口后再点「打开批次」。"
    CHECKPOINT_OPEN = "无法读取或创建本机进度文件。请确认当前 Windows 账户的本地应用数据目录可写、磁盘有空间；不要删除旧断点。"
    CHECKPOINT_CONTENT = "这个批次的进度文件无法识别。原表没有改动，请不要删除旧断点，先联系维护人员。"
    CHECKPOINT_SAVE = "本机进度未写入。请先停止查询，确认本车状态，并请维护人员检查磁盘和本机应用数据目录。"
    BATCH_ACTIVE = "当前窗口已打开一个批次。要更换原表，请先暂停保存并关闭此窗口。"


class OperationError(RuntimeError):
    """错误类别由程序指定，无法承载来源数据。"""

    def __init__(self, issue: Issue):
        self.issue = issue
        super().__init__(issue.value)
