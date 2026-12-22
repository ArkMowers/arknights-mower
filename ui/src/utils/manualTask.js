export const defaultPause = {
  task_type: '计划暂停',
  duration_minutes: 10,
  maintenance_mode: 'pause'
}

export function taskSubmissionError(error) {
  const detail = error.response?.data
  if ((detail?.code || detail?.error) === 'configuration_changed') {
    return detail.message || '当前配置已切换，请刷新页面后再操作'
  }
  return `未确认提交结果：${detail?.message || detail?.error || error.message}，请刷新计划和任务队列后重试`
}

export async function submitManualTask(client, task) {
  try {
    const { data } = await client.post(
      `${import.meta.env.VITE_HTTP_URL}/task`,
      { task },
      { timeout: 30000 }
    )
    return { success: data === '添加任务成功！', message: data }
  } catch (error) {
    return { success: false, message: taskSubmissionError(error) }
  }
}
