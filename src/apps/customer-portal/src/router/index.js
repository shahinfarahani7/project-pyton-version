import { createRouter, createWebHistory } from 'vue-router';

import { session } from '../auth/session';
import AppShell from '../components/AppShell.vue';
import ApiKeysPage from '../pages/ApiKeysPage.vue';
import AccountPage from '../pages/AccountPage.vue';
import BillingPage from '../pages/BillingPage.vue';
import DashboardPage from '../pages/DashboardPage.vue';
import FilesPage from '../pages/FilesPage.vue';
import LoginPage from '../pages/LoginPage.vue';
import MorePage from '../pages/MorePage.vue';
import SupportPage from '../pages/SupportPage.vue';
import TaskChatPage from '../pages/TaskChatPage.vue';
import TaskDetailPage from '../pages/TaskDetailPage.vue';
import UsagePage from '../pages/UsagePage.vue';

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: LoginPage,
      meta: { guest: true },
    },
    {
      path: '/',
      component: AppShell,
      meta: { requiresAuth: true },
      children: [
        { path: '', name: 'dashboard', component: DashboardPage, meta: { titleKey: 'nav.dashboard' } },
        {
          path: 'tasks',
          name: 'tasks',
          component: TaskChatPage,
          meta: { titleKey: 'nav.tasks', hideBottomNav: true, chatLayout: true },
        },
        { path: 'tasks/new', redirect: { name: 'tasks' } },
        {
          path: 'tasks/:id',
          name: 'task-detail',
          component: TaskDetailPage,
          meta: { titleKey: 'tasks.detailTitle', hideBottomNav: true, hideShellHeader: true },
        },
        { path: 'usage', name: 'usage', component: UsagePage, meta: { titleKey: 'nav.usage' } },
        { path: 'billing', name: 'billing', component: BillingPage, meta: { titleKey: 'nav.billing' } },
        { path: 'more', name: 'more', component: MorePage, meta: { titleKey: 'nav.more' } },
        { path: 'files', name: 'files', component: FilesPage, meta: { titleKey: 'nav.files', hideBottomNav: true } },
        { path: 'api-keys', name: 'api-keys', component: ApiKeysPage, meta: { titleKey: 'nav.apiKeys', hideBottomNav: true } },
        { path: 'wallet', redirect: { name: 'billing' } },
        { path: 'account', name: 'account', component: AccountPage, meta: { titleKey: 'nav.account', hideBottomNav: true } },
        { path: 'support', name: 'support', component: SupportPage, meta: { titleKey: 'nav.support', hideBottomNav: true } },
      ],
    },
    {
      path: '/:pathMatch(.*)*',
      redirect: () => {
        if (!session.authenticated) {
          return { name: 'login' };
        }
        return { name: 'dashboard' };
      },
    },
  ],
});

router.beforeEach(async (to) => {
  await session.restore();
  const requiresAuth = to.matched.some((record) => record.meta.requiresAuth);
  if (requiresAuth && !session.authenticated) {
    return { name: 'login', query: { redirect: to.fullPath } };
  }
  if (to.meta.guest && session.authenticated) {
    return { name: 'dashboard' };
  }
  return true;
});

export default router;
