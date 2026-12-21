<script setup lang="ts">
// 聊天主页面。M0 阶段为占位骨架，消息流与输入区在 M1、M2 阶段实现。
</script>

<template>
  <main class="chat-home">
    <h1>gauss · 数学题解答助手</h1>
    <p>上传数学题图片或输入文字，系统将识别题目并给出解题思路、步骤与答案。</p>
  </main>
</template>

<style scoped>
.chat-home {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: 60vh;
  gap: 0.75rem;
  color: #2c3e50;
}
</style>
