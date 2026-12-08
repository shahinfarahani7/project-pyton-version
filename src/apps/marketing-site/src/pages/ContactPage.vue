<script setup>
import { computed, reactive, ref } from 'vue';

import { portalLoginUrl } from '../config/env.js';
import { contactChannels } from '../content/site.js';
import '../home.css';
import '../pages.css';

const glyphs = ['◈', '{ }', '⛨'];
const topics = contactChannels.map((channel) => channel.label);

const form = reactive({ name: '', email: '', company: '', topic: topics[0], message: '' });
const opened = ref(false);

const target = computed(() => contactChannels.find((channel) => channel.label === form.topic) ?? contactChannels[0]);

function send() {
  const subject = `${form.topic} · ${form.company || form.name}`;
  const body = `${form.message}\n\n${form.name}\n${form.email}${form.company ? `\n${form.company}` : ''}`;
  window.location.href = `mailto:${target.value.value}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
  opened.value = true;
}
</script>

<template>
  <div class="em-home em-page">
    <section class="em-section ct-section">
      <div class="container ct-grid">
        <div class="ct-copy">
          <p class="em-eyebrow">Contact</p>
          <h1 class="em-page-hero__title">Talk To<br />The Team.</h1>
          <p class="em-page-hero__lead">Ask for a demo, ask about credits and data handling, or get help sending your first tasks through the API.</p>

          <ul class="ct-channels">
            <li v-for="(channel, index) in contactChannels" :key="channel.label" class="ct-channel">
              <span class="ct-channel__glyph" aria-hidden="true">{{ glyphs[index] }}</span>
              <span class="ct-channel__text">
                <small>{{ channel.label }}</small>
                <a :href="`mailto:${channel.value}`">{{ channel.value }}</a>
              </span>
            </li>
          </ul>

          <a class="ct-portal" :href="portalLoginUrl" target="_blank" rel="noopener noreferrer">
            <span><strong>Already a customer?</strong> Open the customer portal</span>
            <span aria-hidden="true">↗</span>
          </a>
        </div>

        <form class="em-card ct-form" @submit.prevent="send">
          <h2>Send us a message</h2>
          <label>
            <span>Topic</span>
            <select v-model="form.topic" name="topic">
              <option v-for="topic in topics" :key="topic" :value="topic">{{ topic }}</option>
            </select>
          </label>
          <div class="ct-form__row">
            <label>
              <span>Full name</span>
              <input v-model="form.name" type="text" name="name" autocomplete="name" required />
            </label>
            <label>
              <span>Work email</span>
              <input v-model="form.email" type="email" name="email" autocomplete="email" required />
            </label>
          </div>
          <label>
            <span>Company <em>optional</em></span>
            <input v-model="form.company" type="text" name="company" autocomplete="organization" />
          </label>
          <label>
            <span>How can we help?</span>
            <textarea v-model="form.message" name="message" rows="5" required placeholder="Your workload, volume, and timeline." />
          </label>
          <button type="submit" class="em-pill em-pill--solid ct-form__submit">Write the email <span class="em-pill__chev">›</span></button>
          <p class="ct-form__hint" aria-live="polite">
            {{ opened ? `Your email app should now be open with a message to ${target.value}.` : `This opens your email app with the message addressed to ${target.value}.` }}
          </p>
        </form>
      </div>
    </section>
  </div>
</template>
