import { mount } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';

import ApiKeyUsageGuide from './ApiKeyUsageGuide.vue';

describe('ApiKeyUsageGuide JSON body', () => {
  it('documents a single prompt field', () => {
    const wrapper = mount(ApiKeyUsageGuide, {
      props: { workspaceId: 'ws_1', secret: 'emk_test' },
    });

    const snippet = wrapper.get('pre').text();
    expect(snippet).toContain('"prompt": "hi what is your name"');
    expect(snippet).not.toContain('taskType');
    expect(snippet).not.toContain('inputText');
    expect(snippet).not.toContain('instructions');
    expect(wrapper.text()).toContain('prompt');
    expect(wrapper.text()).toContain('required');
  });
});
