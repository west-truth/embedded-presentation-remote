// mygpio_output.c

#include <linux/module.h>
#include <linux/kernel.h>
#include <linux/fs.h>
#include <linux/ioctl.h>
#include <linux/uaccess.h>
#include <linux/io.h>

#define DEVICE_NAME "mygpio_output"
#define MAJOR_NUM   340

#define MYGPIO_MAGIC 'G'
#define SET_PIN      _IO(MYGPIO_MAGIC, 0)

// Raspberry Pi 4 BCM2711 GPIO physical base address.
#define GPIO_PHYS_BASE 0xFE200000
#define GPIO_MAP_SIZE  0x1000

// GPIO register offsets
#define GPFSEL0_OFFSET 0x00
#define GPSET0_OFFSET  0x1C
#define GPCLR0_OFFSET  0x28
#define GPLEV0_OFFSET  0x34


// We use BCM GPIO0 ~ GPIO27.
#define GPIO_MAX 27
#define GPIO_NOT_SET (GPIO_MAX + 1)


// MMIO base address returned by ioremap().
static u8 __iomem *gpio_base;


// Function declarations (for file operations)
static int mygpio_open(struct inode *inode, struct file *file);
static int mygpio_release(struct inode *inode, struct file *file);
static ssize_t mygpio_read(struct file *file, char __user *buf, size_t count, loff_t *offset);
static ssize_t mygpio_write(struct file *file, const char __user *buf, size_t count, loff_t *offset);
static long mygpio_ioctl(struct file *file,  unsigned int cmd, unsigned long arg);

static int __init mygpio_init(void);
static void __exit mygpio_exit(void);


// File operations
static const struct file_operations mygpio_fops = {
    .owner          = THIS_MODULE,
    .open           = mygpio_open,
    .release        = mygpio_release,
    .read           = mygpio_read,
    .write          = mygpio_write,
    .unlocked_ioctl = mygpio_ioctl,
};


// Module init
static int __init mygpio_init(void)
{
    // Map the physical GPIO register region into kernel virtual address space.
    gpio_base = ioremap(GPIO_PHYS_BASE, GPIO_MAP_SIZE);

    if (!gpio_base)
        return -ENOMEM;

    // Register character device.
    if (register_chrdev(MAJOR_NUM, DEVICE_NAME, &mygpio_fops) < 0) {
        iounmap(gpio_base);
        return -EBUSY;
    }

    pr_info("mygpio_output: loaded\n");

    return 0;
}


// Module exit
static void __exit mygpio_exit(void)
{
    unregister_chrdev(MAJOR_NUM, DEVICE_NAME);

    iounmap(gpio_base);

    pr_info("mygpio_output: unloaded\n");
}


/*
 * open()
 *
 * Open the GPIO device.
 *
 *     open("/dev/mygpio_output") -> create one file descriptor
 */
static int mygpio_open(struct inode *inode, struct file *file)
{
    // GPIO_NOT_SET means setup() has not selected a GPIO yet.
    file->private_data = (void *)(unsigned long)GPIO_NOT_SET;

    return 0;
}


/*
 * release()
 *
 * Close the GPIO device and return the selected GPIO to input mode.
 *
 *     close(fd) -> GPIO input mode
 */
static int mygpio_release(struct inode *inode,
                          struct file *file)
{
    unsigned int selected_pin;

    unsigned int reg_index;
    unsigned int bit;

    void __iomem *reg;
    u32 value;

    // Recover the GPIO number from private_data.
    selected_pin = (unsigned int)(unsigned long)file->private_data;

    if (selected_pin <= GPIO_MAX) {

        reg_index = selected_pin / 10;
        bit       = (selected_pin % 10) * 3;

        /*
         * GPFSEL0 : GPIO0  ~ GPIO9
         * GPFSEL1 : GPIO10 ~ GPIO19
         * GPFSEL2 : GPIO20 ~ GPIO29
         */
        reg = gpio_base + GPFSEL0_OFFSET + reg_index * 4;

        /*
        * Return the GPIO pin to input mode.
        *
        * 000 = input
        */
        value = readl(reg);
        value &= ~(0x7U << bit);

        writel(value, reg);
    }

    file->private_data = (void *)(unsigned long)GPIO_NOT_SET;

    return 0;
}


/*
 * ioctl()
 *
 * Select the GPIO pin and configure it as an output.
 *
 *     ioctl(fd, SET_PIN, pin) -> GPIO pin output mode
 */
static long mygpio_ioctl(struct file *file, unsigned int cmd, unsigned long arg)
{
    unsigned int selected_pin;

    unsigned int reg_index;
    unsigned int bit;

    void __iomem *reg;
    u32 value;


    // Check ioctl command and GPIO range.
    if (cmd != SET_PIN || arg > GPIO_MAX)
        return -EINVAL;


    selected_pin = (unsigned int)arg;


    // Store the GPIO number in private_data.
    file->private_data = (void *)(unsigned long)selected_pin;


    /*
     * Start from LOW.
     *
     * GPCLR0 controls GPIO0 ~ GPIO31.
     */
    writel(1U << selected_pin, gpio_base + GPCLR0_OFFSET);

    //Find the correct GPFSEL register and bit position.
    reg_index = selected_pin / 10;
    bit       = (selected_pin % 10) * 3;

    reg = gpio_base
          + GPFSEL0_OFFSET
          + reg_index * 4;


    /*
     * Each GPIO uses 3 bits:
     *
     *     000 = input
     *     001 = output
     */
    value = readl(reg);

    value &= ~(0x7U << bit);
    value |=  (0x1U << bit);

    writel(value, reg);

    return 0;
}


/* Each read returns a fresh sample of the selected pin's level. */
static ssize_t mygpio_read(struct file *file, char __user *buf, size_t count, loff_t *offset)
{
    unsigned int selected_pin = (unsigned int)(unsigned long)file->private_data;
    u32 levels;
    char value;

    if (count == 0)
        return 0;
    if (selected_pin > GPIO_MAX)
        return -EINVAL;

    levels = readl(gpio_base + GPLEV0_OFFSET);
    value = (levels & (1U << selected_pin)) ? '1' : '0';
    if (copy_to_user(buf, &value, 1))
        return -EFAULT;

    return 1;
}

/*
 * write()
 *
 * Set the output value of the GPIO selected by ioctl().
 *
 *     write(fd, "1") -> HIGH
 *     write(fd, "0") -> LOW
 */
static ssize_t mygpio_write(struct file *file, const char __user *buf, size_t count, loff_t *offset)
{
    unsigned int selected_pin;
    char value;

    // Recover GPIO number from private_data.
    selected_pin = (unsigned int)(unsigned long)file->private_data;

    // setup() must be called first.
    if (selected_pin > GPIO_MAX || count < 1)
        return -EINVAL;

    // Read one byte from user space.
    if (copy_from_user(&value, buf, 1))
        return -EFAULT;

    
    // Set or clear the GPIO output.
  
    if (value == '1') {

        writel(1U << selected_pin, gpio_base + GPSET0_OFFSET);

    } else if (value == '0') {

        writel(1U << selected_pin, gpio_base + GPCLR0_OFFSET);

    } else {
        return -EINVAL;
    }

    return 1;
}


// Register module entry/exit functions.
module_init(mygpio_init);
module_exit(mygpio_exit);


MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("BCM2711 course GPIO output driver with pin-level readback");
MODULE_AUTHOR("Your student ID");
