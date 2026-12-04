// SPDX-License-Identifier: GPL-2.0
// W10 mygpio_output.c 확장: 핀별 소유권 보호 + 커널 hrtimer 마감 점멸 + GPLEV0 상태 읽기
#include <linux/atomic.h>
#include <linux/fs.h>
#include <linux/hrtimer.h>
#include <linux/io.h>
#include <linux/ioctl.h>
#include <linux/kernel.h>
#include <linux/ktime.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/uaccess.h>

#define DEVICE_NAME    "mygpio_output"
#define MAJOR_NUM      340

#define MYGPIO_MAGIC   'G'
#define SET_PIN        _IO(MYGPIO_MAGIC, 0)  // 사용할 GPIO 핀 선택
#define SET_TIMER_MS   _IO(MYGPIO_MAGIC, 1)  // 발표 남은 시간(ms), 0이면 예약 취소

// Raspberry Pi 4 BCM2711 GPIO 레지스터 주소 (W10 실습과 동일)
#define GPIO_PHYS_BASE 0xFE200000
#define GPIO_MAP_SIZE  0x1000
#define GPFSEL0_OFFSET 0x00
#define GPSET0_OFFSET  0x1C
#define GPCLR0_OFFSET  0x28
#define GPLEV0_OFFSET  0x34

#define PIN_COUNT      28
#define GPIO_NOT_SET   PIN_COUNT
#define MAX_TIMER_MS   7200000  // 최대 120분
#define WARNING_MS     60000    // 종료 1분 전부터 경고 점멸 (0.5초 간격, 1Hz)
#define FINISH_MS      5000     // 종료 후 5초간 빠른 점멸 (0.125초 간격, 4Hz)
#define WARN_HALF_MS   500
#define FINISH_HALF_MS 125

enum led_mode { MODE_MANUAL, MODE_ARMED, MODE_WARN, MODE_FINISH, MODE_DONE };

static u8 __iomem *gpio_base;

// 핀별 상태 테이블 (인덱스 = BCM GPIO 번호 0~27)
static struct file *owner[PIN_COUNT];
static struct hrtimer timers[PIN_COUNT];
static atomic_t pin_mode[PIN_COUNT];
static bool pin_on[PIN_COUNT];
static u64 warn_ms[PIN_COUNT], end_ms[PIN_COUNT], finish_ms[PIN_COUNT];

// 여러 프로세스의 open/ioctl/read/write/release 요청을 한 번에 하나씩 처리한다.
static DEFINE_MUTEX(gpio_lock);

static const char *mode_name(int mode)
{
	static const char *const names[] = { "MANUAL", "ARMED", "WARN", "FINISH", "DONE" };

	if (mode < 0 || mode > MODE_DONE)
		return "MANUAL";
	return names[mode];
}

static int get_owned_pin(struct file *file)
{
	unsigned long pin = (unsigned long)file->private_data;

	if (pin >= PIN_COUNT || owner[pin] != file)
		return -EINVAL;
	return (int)pin;
}

// 출력 레벨 설정: GPSET0/GPCLR0는 1을 쓴 비트만 동작하므로 다른 핀에 영향이 없다.
static void set_pin_level(int pin, bool high)
{
	if (high)
		writel(1U << pin, gpio_base + GPSET0_OFFSET);
	else
		writel(1U << pin, gpio_base + GPCLR0_OFFSET);
}

// 입출력 방향 설정: GPFSEL 하나에 10핀(핀당 3비트, 000=입력, 001=출력)
static void set_pin_direction(int pin, bool output)
{
	void __iomem *reg = gpio_base + GPFSEL0_OFFSET + (pin / 10) * 4;
	int shift = (pin % 10) * 3;
	u32 value = readl(reg);

	value &= ~(0x7U << shift);
	if (output)
		value |= (0x1U << shift);
	writel(value, reg);
}

// 현재 시각에 맞게 LED를 켜거나 끄고, 다음에 타이머를 깨울 시각(ms)을 돌려준다.
static u64 update_led(int pin, u64 now_ms)
{
	int cur = atomic_read(&pin_mode[pin]);

	// 1) 아직 종료 1분 전이 아니면 꺼 둔 채 1분 전까지 대기
	if (now_ms < warn_ms[pin]) {
		atomic_set(&pin_mode[pin], MODE_ARMED);
		pin_on[pin] = false;
		set_pin_level(pin, false);
		return warn_ms[pin];
	}
	// 2) 종료 후 5초까지 지났으면 끄고 타이머 종료
	if (now_ms >= finish_ms[pin]) {
		atomic_set(&pin_mode[pin], MODE_DONE);
		pin_on[pin] = false;
		set_pin_level(pin, false);
		return 0;
	}
	// 3) 마감 1분 전 구간: 0.5초마다 켜고 끄기 (1Hz)
	if (now_ms < end_ms[pin]) {
		pin_on[pin] = (cur != MODE_WARN) ? true : !pin_on[pin];
		atomic_set(&pin_mode[pin], MODE_WARN);
		set_pin_level(pin, pin_on[pin]);
		return min(now_ms + WARN_HALF_MS, end_ms[pin]);
	}
	// 4) 종료 후 5초 구간: 0.125초마다 빠르게 켜고 끄기 (4Hz)
	pin_on[pin] = (cur != MODE_FINISH) ? true : !pin_on[pin];
	atomic_set(&pin_mode[pin], MODE_FINISH);
	set_pin_level(pin, pin_on[pin]);
	return min(now_ms + FINISH_HALF_MS, finish_ms[pin]);
}

static enum hrtimer_restart mygpio_timer(struct hrtimer *timer)
{
	int pin;
	u64 next_ms;

	for (pin = 0; pin < PIN_COUNT; pin++) {
		if (&timers[pin] == timer)
			break;
	}
	if (pin >= PIN_COUNT)
		return HRTIMER_NORESTART;

	next_ms = update_led(pin, ktime_to_ms(ktime_get()));
	if (next_ms == 0)
		return HRTIMER_NORESTART;

	hrtimer_set_expires(timer, ms_to_ktime(next_ms));
	return HRTIMER_RESTART;
}

static void stop_timer(int pin)
{
	// 실행 중인 타이머 콜백이 완전히 끝날 때까지 기다린 뒤 수동 모드로 복귀
	hrtimer_cancel(&timers[pin]);
	pin_on[pin] = false;
	atomic_set(&pin_mode[pin], MODE_MANUAL);
}

static void release_pin(int pin)
{
	stop_timer(pin);
	set_pin_level(pin, false);
	set_pin_direction(pin, false);
	owner[pin]->private_data = (void *)(unsigned long)GPIO_NOT_SET;
	owner[pin] = NULL;
}

static int select_pin(struct file *file, unsigned long pin)
{
	if (pin >= PIN_COUNT)
		return -EINVAL;
	if (owner[pin] == file)
		return 0;
	if (owner[pin] != NULL)
		return -EBUSY;  // 다른 프로세스가 이미 사용 중인 핀
	if (get_owned_pin(file) >= 0)
		return -EINVAL; // 열린 파일 하나당 핀 하나만 소유

	owner[pin] = file;
	file->private_data = (void *)pin;
	set_pin_level(pin, false);
	set_pin_direction(pin, true);
	return 0;
}

static int start_timer(int pin, unsigned long remaining_ms)
{
	u64 now_ms, next_ms;

	if (remaining_ms > MAX_TIMER_MS)
		return -EINVAL;

	stop_timer(pin);
	if (remaining_ms == 0) {
		set_pin_level(pin, false);
		return 0;
	}

	now_ms = ktime_to_ms(ktime_get());
	end_ms[pin] = now_ms + remaining_ms;
	warn_ms[pin] = (remaining_ms > WARNING_MS) ? (end_ms[pin] - WARNING_MS) : now_ms;
	finish_ms[pin] = end_ms[pin] + FINISH_MS;

	next_ms = update_led(pin, now_ms);
	hrtimer_start(&timers[pin], ms_to_ktime(next_ms), HRTIMER_MODE_ABS);
	return 0;
}

static int mygpio_open(struct inode *inode, struct file *file)
{
	file->private_data = (void *)(unsigned long)GPIO_NOT_SET;
	return 0;
}

static int mygpio_release(struct inode *inode, struct file *file)
{
	int pin;

	mutex_lock(&gpio_lock);
	pin = get_owned_pin(file);
	if (pin >= 0)
		release_pin(pin);
	mutex_unlock(&gpio_lock);
	return 0;
}

static long mygpio_ioctl(struct file *file, unsigned int cmd, unsigned long arg)
{
	int pin, result = -EINVAL;

	mutex_lock(&gpio_lock);
	if (cmd == SET_PIN) {
		result = select_pin(file, arg);
	} else if (cmd == SET_TIMER_MS) {
		pin = get_owned_pin(file);
		if (pin >= 0)
			result = start_timer(pin, arg);
	}
	mutex_unlock(&gpio_lock);
	return result;
}

static ssize_t mygpio_read(struct file *file, char __user *buf, size_t count, loff_t *offset)
{
	char text[16];
	int pin, level, mode;
	size_t len;

	if (count == 0)
		return 0;

	mutex_lock(&gpio_lock);
	pin = get_owned_pin(file);
	if (pin < 0) {
		mutex_unlock(&gpio_lock);
		return -EINVAL;
	}
	level = (readl(gpio_base + GPLEV0_OFFSET) >> pin) & 1;
	mode = atomic_read(&pin_mode[pin]);
	mutex_unlock(&gpio_lock);

	// 1바이트만 읽으면 '0'/'1' (기존 호환), 길게 읽으면 "1 WARN\n" 형태 반환
	len = scnprintf(text, sizeof(text), "%d %s\n", level, mode_name(mode));
	if (len > count)
		len = count;
	if (copy_to_user(buf, text, len))
		return -EFAULT;
	return len;
}

static ssize_t mygpio_write(struct file *file, const char __user *buf, size_t count, loff_t *offset)
{
	char value;
	int pin;

	if (count == 0)
		return -EINVAL;
	if (copy_from_user(&value, buf, 1))
		return -EFAULT;
	if (value != '0' && value != '1')
		return -EINVAL;

	mutex_lock(&gpio_lock);
	pin = get_owned_pin(file);
	if (pin >= 0) {
		stop_timer(pin);
		set_pin_level(pin, value == '1');
	}
	mutex_unlock(&gpio_lock);
	return pin < 0 ? -EINVAL : 1;
}

static const struct file_operations mygpio_fops = {
	.owner          = THIS_MODULE,
	.open           = mygpio_open,
	.release        = mygpio_release,
	.read           = mygpio_read,
	.write          = mygpio_write,
	.unlocked_ioctl = mygpio_ioctl,
};

static int __init mygpio_init(void)
{
	int pin, err;

	gpio_base = ioremap(GPIO_PHYS_BASE, GPIO_MAP_SIZE);
	if (!gpio_base)
		return -ENOMEM;

	for (pin = 0; pin < PIN_COUNT; pin++) {
		atomic_set(&pin_mode[pin], MODE_MANUAL);
		hrtimer_setup(&timers[pin], mygpio_timer, CLOCK_MONOTONIC, HRTIMER_MODE_ABS);
	}

	err = register_chrdev(MAJOR_NUM, DEVICE_NAME, &mygpio_fops);
	if (err < 0) {
		iounmap(gpio_base);
		return err;
	}
	pr_info("mygpio_output: loaded\n");
	return 0;
}

static void __exit mygpio_exit(void)
{
	int pin;

	unregister_chrdev(MAJOR_NUM, DEVICE_NAME);
	mutex_lock(&gpio_lock);
	for (pin = 0; pin < PIN_COUNT; pin++) {
		if (owner[pin] != NULL)
			release_pin(pin);
	}
	mutex_unlock(&gpio_lock);
	iounmap(gpio_base);
	pr_info("mygpio_output: unloaded\n");
}

module_init(mygpio_init);
module_exit(mygpio_exit);

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("BCM2711 GPIO output driver with pin ownership and hrtimer");
MODULE_AUTHOR("Team 8");
