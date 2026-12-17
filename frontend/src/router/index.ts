import { createRouter, createWebHistory } from 'vue-router'
import KnowledgeView from '../views/KnowledgeView.vue'
import KnowledgeDetailView from '../views/KnowledgeDetailView.vue'
import LoginView from '../views/LoginView.vue'
import ChatView from '../views/ChatView.vue'
import MemoryView from '../views/MemoryView.vue'
import ShareView from '../views/ShareView.vue'
import { useAuthStore } from '../stores/auth'

/**
 * 路由配置：
 * /login             登录 / 注册（公开）
 * /share/:shareId    公开只读分享页（公开）
 * /                  重定向到知识库
 * /knowledge         知识库首页（默认落地页）
 * /knowledge/:id     知识库详情（资料列表）
 * /memory            长期记忆面板
 * /chat              单库多轮对话（无知识库即通用对话）
 *
 * 除公开页外统一走登录守卫；浏览器只有 HttpOnly session cookie，刷新页面时
 * 由 auth store 调 /auth/session 恢复用户与 CSRF 令牌。
 */
const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    { path: '/login', name: 'login', component: LoginView },
    { path: '/share/:shareId', name: 'share', component: ShareView, meta: { public: true } },
    { path: '/', redirect: { name: 'knowledge' } },
    { path: '/knowledge', name: 'knowledge', component: KnowledgeView },
    { path: '/knowledge/:id', name: 'knowledge-detail', component: KnowledgeDetailView },
    { path: '/memory', name: 'memory', component: MemoryView },
    { path: '/chat', name: 'chat', component: ChatView },
  ],
})

router.beforeEach(async (to) => {
  if (to.meta.public) return true
  const auth = useAuthStore()
  await auth.ensureInitialized()

  if (to.name === 'login') {
    return auth.isAuthenticated ? { name: 'knowledge' } : true
  }
  if (!auth.isAuthenticated) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  return true
})

export default router
