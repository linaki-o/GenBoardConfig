/**
 * @file hv_cal_Pinshare.c
 * @brief Init Pinshare of Project.
 *
 * @verbatim
 * ==============================================================================
 *                        ##### How to use #####
 * ==============================================================================
 *
 *
 @ endverbatim
 *
 * @author HiView SoC Software Team
 * @version 3.0.0.1
 * @date 2026-12-21 15:37:46
 */
#include "hv_cal_Pinshare.h"
#include "hv_cal_Gpio.h"
#include "hv_vos_Comm.h"
#define CHIP_REG_MAX_BIT_NUM   32

const static UINT32 PinshareArray[][4] = {
    {0x110b8818, 20, 21, 0x1},//reg_mi2c_scl_func_sel
    {0x110b8818, 30, 31, 0x0},//reg_mi2c_scl_pin_sel
    {0x110b8848, 9, 10, 0x0},//reg_stby_gpio_i_in_sel
    {0x110b8818, 22, 29, 0x49},//reg_mi2c_scl_io_ctrl
    {0x110b881c, 0, 1, 0x1},//reg_mi2c_sda_func_sel
    {0x110b881c, 14, 15, 0x0},//reg_mi2c_sda_pin_sel
    {0x110b881c, 6, 13, 0x49},//reg_mi2c_sda_io_ctrl
    {0x110b8828, 17, 18, 0x1},//reg_prog_spi_wp_func_sel
    {0x110b882c, 7, 8, 0x0},//reg_prog_spi_wp_pin_sel
    {0x110b8828, 19, 26, 0x69},//reg_prog_spi_wp_io_ctrl
    {0x110b8804, 18, 19, 0x0},//reg_hdmi_rx0_cable_det_in_sel
    {0x110b8804, 30, 31, 0x0},//reg_hdmi_rx0_cable_det_use_sel
    {0x110b8804, 17, 17, 0x1},//reg_hdmi_rx0_cable_det_func_sel
    {0x110b8838, 30, 30, 0x0},//reg_stby_gp5_func_sel
    {0x110b883c, 15, 16, 0x0},//reg_stby_gp5_pin_sel
    {0x110b883c, 0, 7, 0x58},//reg_stby_gp5_io_ctrl
    {0x110b8800, 27, 27, 0x1},//reg_hdmi_edid_wp_func_sel
    {0x110b8804, 15, 16, 0x0},//reg_hdmi_edid_wp_pin_sel
    {0x110b8804, 0, 7, 0x59},//reg_hdmi_edid_wp_io_ctrl
    {0x110b880c, 22, 23, 0x2},//reg_hdmi_rx0_hpd_func_sel
    {0x110b8810, 7, 8, 0x0},//reg_hdmi_rx0_hpd_pin_sel
    {0x110b8808, 28, 30, 0x2},//reg_hdmi_rx0_ddc1_func_sel
    {0x110b880c, 20, 21, 0x0},//reg_hdmi_rx0_ddc1_pin_sel
    {0x110b8820, 30, 31, 0x0},//reg_hdmi_rx0_ddc1_in_use_sel
    {0x110b880c, 0, 1, 0x0},//reg_hdmi_rx0_ddc1_in_in_sel
    {0x110b880c, 5, 12, 0xce},//reg_hdmi_rx0_ddc1_io_ctrl
    {0x110b8808, 3, 5, 0x2},//reg_hdmi_rx0_ddc0_func_sel
    {0x110b8808, 26, 27, 0x0},//reg_hdmi_rx0_ddc0_pin_sel
    {0x110b8808, 8, 9, 0x0},//reg_hdmi_rx0_ddc0_in_use_sel
    {0x110b8808, 6, 7, 0x0},//reg_hdmi_rx0_ddc0_in_in_sel
    {0x110b8808, 11, 18, 0xc8},//reg_hdmi_rx0_ddc0_io_ctrl
    {0x110b8850, 9, 11, 0x3},//reg_vga_sda_func_sel
    {0x110b8850, 27, 28, 0x0},//reg_vga_sda_pin_sel
    {0x110b884c, 12, 13, 0x0},//reg_vga_ddc1_in_in_sel
    {0x110b8850, 12, 19, 0xcf},//reg_vga_sda_io_ctrl
    {0x110b884c, 16, 18, 0x3},//reg_vga_scl_func_sel
    {0x110b8850, 7, 8, 0x0},//reg_vga_scl_pin_sel
    {0x110b884c, 10, 11, 0x0},//reg_vga_ddc0_in_in_sel
    {0x110b884c, 19, 26, 0xcf},//reg_vga_scl_io_ctrl
    {0x110b883c, 17, 17, 0x1},//reg_stby_gp6_func_sel
    {0x110b8840, 7, 8, 0x0},//reg_stby_gp6_pin_sel
    {0x110b883c, 18, 25, 0x58},//reg_stby_gp6_io_ctrl
    {0x110b8824, 31, 31, 0x0},//reg_vga_det_use_sel
    {0x110b8840, 9, 10, 0x2},//reg_stby_gp7_func_sel
    {0x110b8840, 26, 27, 0x0},//reg_stby_gp7_pin_sel
    {0x110b8840, 11, 18, 0x29},//reg_stby_gp7_io_ctrl
    {0x110b8840, 28, 29, 0x0},//reg_stby_gp8_func_sel
    {0x110b8844, 15, 16, 0x0},//reg_stby_gp8_pin_sel
    {0x110b8848, 16, 18, 0x1},//reg_uart0_sin_use_sel
    {0x110b8848, 14, 15, 0x0},//reg_uart0_sin_in_sel
    {0x110b8844, 0, 7, 0x68},//reg_stby_gp8_io_ctrl
    {0x1101015c, 22, 24, 0x0},//reg_i2s_ws_out_func_sel
    {0x11010160, 0, 7, 0x0},//reg_i2s_ws_out_io_ctrl
    {0x11010158, 24, 26, 0x0},//reg_i2s_sd_out_func_sel
    {0x1101015c, 0, 7, 0x0},//reg_i2s_sd_out_io_ctrl
    {0x11010150, 22, 23, 0x0},//reg_i2s_mute_func_sel
    {0x11010154, 0, 7, 0x20},//reg_i2s_mute_io_ctrl
    {0x11010134, 22, 23, 0x1},//reg_gpio5_func_sel
    {0x11010138, 7, 8, 0x0},//reg_gpio5_pin_sel
    {0x11010100, 2, 3, 0x0},//reg_cpu_gpio_i_in_sel
    {0x11010134, 24, 31, 0x69},//reg_gpio5_io_ctrl
    {0x1101014c, 22, 24, 0x1},//reg_i2s_mck_func_sel
    {0x11010150, 15, 16, 0x0},//reg_i2s_mck_pin_sel
    {0x11010150, 0, 7, 0x69},//reg_i2s_mck_io_ctrl
    {0x11010154, 22, 24, 0x1},//reg_i2s_sck_func_sel
    {0x11010158, 15, 16, 0x0},//reg_i2s_sck_pin_sel
    {0x11010158, 0, 7, 0x69},//reg_i2s_sck_io_ctrl
    {0x110b882c, 22, 23, 0x1},//reg_pwr_on_func_sel
    {0x110b8830, 0, 1, 0x0},//reg_pwr_on_pin_sel
    {0x110b882c, 24, 31, 0x69},//reg_pwr_on_io_ctrl
    {0x11010164, 28, 30, 0x1},//reg_uart_tx_func_sel
    {0x11010168, 15, 16, 0x0},//reg_uart_tx_pin_sel
    {0x11010168, 0, 7, 0x69},//reg_uart_tx_io_ctrl
    {0x11010164, 4, 5, 0x1},//reg_uart_rx_func_sel
    {0x11010164, 6, 13, 0x69},//reg_uart_rx_io_ctrl
    {0x11010148, 22, 24, 0x5},//reg_i2cm0_sda_func_sel
    {0x1101014c, 0, 7, 0x59},//reg_i2cm0_sda_io_ctrl
    {0x11010144, 22, 24, 0x4},//reg_i2cm0_scl_func_sel
    {0x11010148, 0, 7, 0x59},//reg_i2cm0_scl_io_ctrl
    {0x110b8844, 17, 17, 0x1},//reg_stby_gp9_func_sel
    {0x110b8848, 7, 8, 0x0},//reg_stby_gp9_pin_sel
    {0x110b8844, 18, 25, 0x69},//reg_stby_gp9_io_ctrl
    {0x110b8800, 2, 3, 0x1},//reg_i2c_scl_func_sel
    {0x110b8800, 12, 13, 0x0},//reg_i2c_scl_pin_sel
    {0x110b8800, 4, 11, 0x69},//reg_i2c_scl_io_ctrl
    {0x110b8800, 14, 16, 0x1},//reg_i2c_sda_func_sel
    {0x110b8800, 25, 26, 0x0},//reg_i2c_sda_pin_sel
    {0x110b8800, 17, 24, 0x69},//reg_i2c_sda_io_ctrl
    {0x11010100, 10, 11, 0x1},//reg_gpio0_func_sel
    {0x11010100, 27, 28, 0x0},//reg_gpio0_pin_sel
    {0x11010100, 12, 19, 0x69},//reg_gpio0_io_ctrl
    {0x11010124, 0, 2, 0x1},//reg_gpio1_func_sel
    {0x11010124, 18, 19, 0x0},//reg_gpio1_pin_sel
    {0x11010124, 3, 10, 0x69},//reg_gpio1_io_ctrl
    {0x11010128, 22, 24, 0x1},//reg_gpio2_func_sel
    {0x1101012c, 15, 16, 0x0},//reg_gpio2_pin_sel
    {0x1101012c, 0, 7, 0x69},//reg_gpio2_io_ctrl
    {0x110b882c, 9, 9, 0x1},//reg_pwr_key_func_sel
    {0x110b882c, 20, 21, 0x0},//reg_pwr_key_pin_sel
    {0x110b882c, 10, 11, 0x0},//reg_pwr_key_in_sel
    {0x110b882c, 12, 19, 0x58},//reg_pwr_key_io_ctrl
    {0x110b8830, 21, 21, 0x0},//reg_stby_gp10_func_sel
    {0x110b8830, 22, 29, 0x0},//reg_stby_gp10_io_ctrl
    {0x110b8828, 27, 29, 0x1},//reg_stby_gp0_func_sel
    {0x110b8830, 19, 20, 0x0},//reg_stby_gp0_pin_sel
    {0x110b8830, 4, 11, 0xc9},//reg_stby_gp0_io_ctrl
    {0x110b8834, 0, 2, 0x1},//reg_stby_gp1_func_sel
    {0x110b8834, 18, 19, 0x0},//reg_stby_gp1_pin_sel
    {0x110b8834, 3, 10, 0xc9},//reg_stby_gp1_io_ctrl
    {0x110b8838, 13, 20, 0x0},//reg_stby_gp4_io_ctrl
    {0x110b8838, 12, 12, 0x0},//reg_stby_gp4_func_sel
};

static const UCHAR8 GpioConfig[][3] =
{
   /* index, direction, default level */
   {1,0,0},
   {2,0,0},
   {7,1,0},
   {11,0,0},
   {42,1,0},
   {43,0,0},
   {44,0,0},
   {66,0,0},
   {67,1,0},
   {68,1,0},
   {71,0,0},
   {76,0,0},
   {77,0,0},
   {81,0,0},
   {82,0,0},
   {83,0,0},
   {86,1,0},
   {87,1,0},
};

const static UINT32 BitMaskArray[CHIP_REG_MAX_BIT_NUM] =
{
    BIT_0 - 1,
    BIT_1 - 1,
    BIT_2 - 1,
    BIT_3 - 1,
    BIT_4 - 1,
    BIT_5 - 1,
    BIT_6 - 1,
    BIT_7 - 1,
    BIT_8 - 1,
    BIT_9 - 1,
    BIT_10 - 1,
    BIT_11 - 1,
    BIT_12 - 1,
    BIT_13 - 1,
    BIT_14 - 1,
    BIT_15 - 1,
    BIT_16 - 1,
    BIT_17 - 1,
    BIT_18 - 1,
    BIT_19 - 1,
    BIT_20 - 1,
    BIT_21 - 1,
    BIT_22 - 1,
    BIT_23 - 1,
    BIT_24 - 1,
    BIT_25 - 1,
    BIT_26 - 1,
    BIT_27 - 1,
    BIT_28 - 1,
    BIT_29 - 1,
    BIT_30 - 1,
    BIT_31 - 1,
};
static inline UINT32 Hv_PinShare_GetMask(UINT32 uiBitLength)
{
    if(uiBitLength >= CHIP_REG_MAX_BIT_NUM)
    {
        return 0;
    }
    return BitMaskArray[uiBitLength];
}

/**
 * @brief initialize pinshare.
 */
VOID Hv_Cal_Pinshare_Init(VOID)
{
    UINT32 uiArrayNum = 0;
    UINT32 uiLoop = 0;
    UINT32 uiMask = 0;
    UINT32 uiBitLength = 0;

    /*Gpio Default Config*/
    uiArrayNum = sizeof (GpioConfig) / sizeof (GpioConfig[0]);
    for (uiLoop = 0; uiLoop < uiArrayNum; uiLoop++)
    {
        Hv_Cal_Gpio_SetPinLevel(GpioConfig[uiLoop][0], (GpioLevel)GpioConfig[uiLoop][2]);
        Hv_Cal_Gpio_SetDirection(GpioConfig[uiLoop][0],(GpioDir)GpioConfig[uiLoop][1]);
    }

    /*Pinshare Config*/
    uiArrayNum = sizeof (PinshareArray) / sizeof (PinshareArray[0]);

    for (uiLoop = 0; uiLoop < uiArrayNum; uiLoop++)
    {
        uiBitLength = PinshareArray[uiLoop][2] - PinshareArray[uiLoop][1] + 1;
        if (uiBitLength >= CHIP_REG_MAX_BIT_NUM)
        {
            HV_W32(PinshareArray[uiLoop][0], PinshareArray[uiLoop][3]);
        }
        else
        {
            uiMask = Hv_PinShare_GetMask(uiBitLength);
            HV_W32_MASK(PinshareArray[uiLoop][0], (uiMask << PinshareArray[uiLoop][1]),
                       (PinshareArray[uiLoop][3] << PinshareArray[uiLoop][1]));
        }
    }

    return;
}