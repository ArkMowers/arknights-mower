<script setup>
import { computed, inject, ref } from 'vue'
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import SettingsChoice from '@/components/SettingsChoice.vue'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsNote from '@/configuration/kit/SettingsNote.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'

// 邮件提醒：先决定要不要提醒、提醒哪些事，再填写发件邮箱，最后是收件人和邮件内容。
// 测试邮件放在发件邮箱旁边，填完就能确认能否收到；关闭提醒时也可以测试。
defineOptions({ name: 'EmailSettings' })

const store = useConfigStore()
const axios = inject('axios')

const test_result = ref('')
const testing = ref(false)
const test_error = ref(false)

const {
  mail_enable,
  mail_attach_error_screenshot,
  account,
  pass_code,
  recipient,
  mail_subject,
  custom_smtp_server,
  notification_level,
  timezone_offset
} = storeToRefs(store)

async function test_email() {
  if (testing.value) return
  testing.value = true
  test_error.value = false
  test_result.value = '正在发送……'
  try {
    const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/test-email`)
    test_result.value = response.data
    test_error.value = String(response.data).startsWith('邮件发送失败')
  } catch (error) {
    test_error.value = true
    test_result.value =
      error.response?.data?.message || error.message || '发送失败，请检查邮箱设置后重试'
  } finally {
    testing.value = false
  }
}

const levels = [
  { label: '全部', value: 'INFO' },
  { label: '警告和错误', value: 'WARNING' },
  { label: '仅错误', value: 'ERROR' }
]
const levelDescriptions = {
  INFO: '基建报告、公招汇总和 MAA 作战掉落汇总，以及所有警告和错误。',
  WARNING: '公招出现稀有标签、月卡即将到期、贸易站漏单等警告，以及所有错误。',
  ERROR: '只在 Mower 启动失败、专精训练安排失败、MAA 调用出错等错误时发送。'
}

const mailboxTypes = [
  { label: 'QQ 邮箱', value: 'qq' },
  { label: '自定义 SMTP', value: 'custom' }
]
const mailboxType = computed({
  get: () => (custom_smtp_server.value.enable ? 'custom' : 'qq'),
  set: (value) => (custom_smtp_server.value.enable = value === 'custom')
})
const encryptionOptions = [
  { label: 'SSL/TLS', value: 'tls' },
  { label: 'STARTTLS', value: 'starttls' }
]
</script>

<template>
  <div class="email-settings settings-stack">
    <SettingsGroup anchor="email" title="邮件提醒">
      <SettingsRow label="启用邮件提醒">
        <n-switch v-model:value="mail_enable" aria-label="启用邮件提醒" />
      </SettingsRow>
      <SettingsRow label="通知等级" :description="levelDescriptions[notification_level] ?? ''">
        <SettingsChoice
          :value="notification_level"
          :options="levels"
          label="通知等级"
          @update:value="notification_level = $event"
        />
      </SettingsRow>
      <SettingsRow
        label="异常邮件附带截图"
        description="画面相关的警告和错误附带近期截图，方便判断出了什么问题；基报和专三完成截图不受影响。"
        :disabled="!mail_enable"
      >
        <n-switch
          v-model:value="mail_attach_error_screenshot"
          :disabled="!mail_enable"
          aria-label="异常邮件附带截图"
        />
      </SettingsRow>
    </SettingsGroup>

    <SettingsGroup anchor="sender" title="发件邮箱" description="Mower 用这个邮箱发出提醒。">
      <SettingsRow label="邮箱类型">
        <SettingsChoice
          :value="mailboxType"
          :options="mailboxTypes"
          label="邮箱类型"
          @update:value="mailboxType = $event"
        />
      </SettingsRow>
      <template v-if="custom_smtp_server.enable">
        <SettingsRow label="SMTP 服务器" description="邮箱服务商提供的发信服务器地址。">
          <n-input
            v-model:value="custom_smtp_server.server"
            placeholder="例如 smtp.example.com"
            :input-props="{ 'aria-label': 'SMTP服务器', spellcheck: false }"
          />
        </SettingsRow>
        <SettingsRow label="加密方式">
          <SettingsChoice
            :value="custom_smtp_server.encryption"
            :options="encryptionOptions"
            label="加密方式"
            @update:value="custom_smtp_server.encryption = $event"
          />
        </SettingsRow>
        <SettingsRow label="端口号" description="SSL/TLS 通常为 465，STARTTLS 通常为 587。">
          <mower-input-number
            v-model:value="custom_smtp_server.ssl_port"
            :show-button="false"
            :input-props="{ 'aria-label': '端口号' }"
          />
        </SettingsRow>
      </template>
      <SettingsRow :label="custom_smtp_server.enable ? '账号' : 'QQ 邮箱'">
        <n-input
          v-model:value="account"
          :placeholder="custom_smtp_server.enable ? '发件邮箱账号' : '例如 12345@qq.com'"
          :input-props="{
            'aria-label': custom_smtp_server.enable ? '账号' : 'QQ邮箱',
            spellcheck: false
          }"
        />
      </SettingsRow>
      <SettingsRow :label="custom_smtp_server.enable ? '密码' : '授权码'">
        <template v-if="!custom_smtp_server.enable" #description>
          在 QQ 邮箱设置中开启 SMTP 服务后获得的授权码，不是 QQ 密码。
          <a
            class="settings-link"
            href="https://help.mail.qq.com/detail/106/985"
            target="_blank"
            rel="noopener noreferrer"
            >查看获取方法</a
          >
        </template>
        <n-input
          v-model:value="pass_code"
          type="password"
          show-password-on="click"
          :input-props="{
            'aria-label': custom_smtp_server.enable ? '密码' : '授权码',
            autocomplete: 'off'
          }"
        />
      </SettingsRow>
      <SettingsRow
        label="发送测试邮件"
        description="按当前设置发一封测试邮件；没有开启提醒时也可以测试。"
      >
        <n-button :loading="testing" :disabled="testing" @click="test_email">发送测试邮件</n-button>
        <template v-if="test_result" #extra>
          <p
            class="settings-output"
            :class="{ 'settings-output--error': test_error }"
            role="status"
          >
            {{ test_result }}
          </p>
        </template>
      </SettingsRow>
    </SettingsGroup>
    <!-- 填好发件邮箱、收到测试邮件后容易漏开最上面的总开关：没有开启时在测试邮件下方提醒并可直接开启。 -->
    <SettingsNote v-if="!mail_enable" type="warning" class="email-disabled-note">
      邮件提醒尚未开启，Mower 不会发送提醒邮件。
      <template #action>
        <n-button text type="primary" @click="mail_enable = true">开启邮件提醒</n-button>
      </template>
    </SettingsNote>

    <SettingsGroup anchor="content" title="收件与内容">
      <SettingsRow
        label="收件人"
        description="不填写时，邮件发送到发件邮箱；可以添加多个地址。"
        stacked
      >
        <n-dynamic-input
          v-model:value="recipient"
          placeholder="收件邮箱地址"
          class="email-recipients"
        />
      </SettingsRow>
      <SettingsRow label="标题前缀" description="写在邮件标题开头，用来区分多个 Mower 发出的邮件。">
        <n-input
          v-model:value="mail_subject"
          placeholder="例如 [主号]"
          :input-props="{ 'aria-label': '标题前缀' }"
        />
      </SettingsRow>
      <SettingsRow
        label="时差修正"
        description="收件人与这台电脑的时差。帮其他时区的朋友代挂时填写，邮件中的任务时间会换算成对方的当地时间。"
      >
        <mower-input-number
          v-model:value="timezone_offset"
          :precision="0"
          :input-props="{ 'aria-label': '时差修正' }"
        >
          <template #suffix>小时</template>
        </mower-input-number>
      </SettingsRow>
    </SettingsGroup>
  </div>
</template>

<style scoped>
.email-settings {
  min-width: 0;
}

/* 提醒紧贴在发件邮箱下方，和测试邮件看作同一处。 */
.email-disabled-note {
  margin-top: -16px;
}

.email-recipients :deep(.n-dynamic-input-item + .n-dynamic-input-item) {
  margin-top: 8px;
}
</style>
