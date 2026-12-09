import { mount } from '@vue/test-utils';
import { nextTick } from 'vue';
import { describe, expect, it } from 'vitest';

import OtpCodeInput from './OtpCodeInput.vue';

function mountCode(initial = '817028') {
  const wrapper = mount(OtpCodeInput, {
    props: {
      modelValue: initial,
      testId: 'login-otp',
      'onUpdate:modelValue': (value) => wrapper.setProps({ modelValue: value }),
    },
    attachTo: document.body,
  });
  return wrapper;
}

function cells(wrapper) {
  return wrapper.findAll('[data-testid="login-otp-cell"]').map((cell) => cell.text()).join('');
}

describe('OtpCodeInput', () => {
  it('deletes the last digit when Backspace is pressed at the start of a full code', async () => {
    const wrapper = mountCode();
    const input = wrapper.get('input');
    input.element.setSelectionRange(0, 0);

    await input.trigger('keydown', { key: 'Backspace' });

    expect(wrapper.props('modelValue')).toBe('81702');
    expect(cells(wrapper)).toBe('81702');
    expect(input.element.selectionStart).toBe(5);
  });

  it('replaces the digit at the caret when the code is already full', async () => {
    const wrapper = mountCode();
    const input = wrapper.get('input');
    input.element.setSelectionRange(2, 2);

    await input.trigger('keydown', { key: '4' });

    expect(wrapper.props('modelValue')).toBe('814028');
    expect(cells(wrapper)).toBe('814028');
    expect(input.element.selectionStart).toBe(3);

    input.element.setSelectionRange(3, 3);
    await input.trigger('keydown', { key: '5' });
    expect(cells(wrapper)).toBe('814528');
  });

  it('replaces the last digit when typing at the end of a full code', async () => {
    const wrapper = mountCode();
    const input = wrapper.get('input');
    input.element.setSelectionRange(6, 6);

    await input.trigger('beforeinput', { inputType: 'insertText', data: '9' });

    expect(cells(wrapper)).toBe('817029');
    expect(input.element.selectionStart).toBe(6);
  });

  it('does not apply the same key twice when beforeinput follows keydown', async () => {
    const wrapper = mountCode();
    const input = wrapper.get('input');
    input.element.setSelectionRange(0, 0);
    input.element.dispatchEvent(new KeyboardEvent('keydown', { key: '4', bubbles: true, cancelable: true }));
    input.element.dispatchEvent(
      new InputEvent('beforeinput', { inputType: 'insertText', data: '4', bubbles: true, cancelable: true }),
    );
    await nextTick();

    expect(wrapper.props('modelValue')).toBe('417028');
  });

  it('appends digits until the code is full', async () => {
    const wrapper = mountCode('12');
    const input = wrapper.get('input');
    input.element.value = '123';
    input.element.setSelectionRange(3, 3);

    await input.trigger('input');

    expect(cells(wrapper)).toBe('123');
  });

  it('replaces a full code when a new code is pasted', async () => {
    const wrapper = mountCode();
    const input = wrapper.get('input');
    input.element.setSelectionRange(6, 6);
    const event = new Event('paste', { bubbles: true, cancelable: true });
    Object.defineProperty(event, 'clipboardData', { value: { getData: () => '654321' } });

    input.element.dispatchEvent(event);
    await nextTick();

    expect(event.defaultPrevented).toBe(true);
    expect(cells(wrapper)).toBe('654321');
  });

  it('selects the clicked digit so the next key replaces it', async () => {
    const wrapper = mountCode();
    wrapper.findAll('[data-testid="login-otp-cell"]').forEach((cell, index) => {
      cell.element.getBoundingClientRect = () => ({
        left: index * 40,
        width: 32,
        right: index * 40 + 32,
        top: 0,
        bottom: 48,
        height: 48,
        x: index * 40,
        y: 0,
        toJSON() {},
      });
    });

    await wrapper.get('.otp-blocks').trigger('pointerup', { clientX: 96, button: 0, pointerType: 'mouse' });

    const input = wrapper.get('input').element;
    expect(document.activeElement).toBe(input);
    expect(input.selectionStart).toBe(2);
    expect(input.selectionEnd).toBe(3);
    expect(wrapper.get('[data-testid="login-otp-cell"].is-active').text()).toBe('7');
  });

  it('selects the whole code for correction', async () => {
    const wrapper = mountCode();

    wrapper.vm.focusForCorrection();
    await nextTick();

    const input = wrapper.get('input').element;
    expect(document.activeElement).toBe(input);
    expect(input.selectionStart).toBe(0);
    expect(input.selectionEnd).toBe(6);
  });
});
