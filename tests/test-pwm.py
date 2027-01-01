#!/usr/bin/env python3
"""Compile the actual patched PWM helpers against a mock byte-register backend.

Usage: python3 test-pwm.py /path/to/patched/it87.c
This checks software/register sequencing, not electrical or firmware behavior.
"""
import argparse
import csv
import os
import shlex
import pathlib
import re
import subprocess
import tempfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("source", type=pathlib.Path)
parser.add_argument("--cc", default=os.environ.get("CC", "cc"))
parser.add_argument("--sanitize", action="store_true", help="enable UBSan")
args = parser.parse_args()
source = args.source.read_text()
has_fast = "static int it87_h2ram_update_manual_duty(" in source
has_staged = "struct it87_curve_image {" in source
profiles = list(csv.DictReader(pathlib.Path(__file__).with_name("pwm-profiles.csv").open()))
# Maintain an independent versioned capability fixture; don't silently omit newly added chips.
enum = re.search(r"enum chips\s*\{(.*?)\};", source, re.S).group(1)
chips = set(re.findall(r"\bit\d+\b", enum))
if chips != {p["chip"] for p in profiles}:
    raise SystemExit(f"Chip coverage changed: missing={chips-{p['chip'] for p in profiles}}, stale={ {p['chip'] for p in profiles}-chips}; review and update pwm-profiles.csv")
table = source.split("static const struct it87_devices it87_devices[] = {", 1)[1].split("\n};", 1)[0]
entries = dict(re.findall(r"\[(it\d+)\]\s*=\s*\{(.*?)\n\s*\},", table, re.S))
for p in profiles:
    body = entries[p["chip"]]
    feats = set(re.findall(r"FEAT_\w+", re.search(r"\.features\s*=\s*(.*?),", body, re.S)[1]))
    expected = {
        "channels": next((n for label, n in (("SIX",6),("FIVE",5),("FOUR",4)) if "FEAT_"+label+"_PWM" in feats), 3),
        "duty8": int("FEAT_NEWER_AUTOPWM" in feats),
        "legacy_curve": int("FEAT_OLD_AUTOPWM" in feats and not ((p["chip"]=="it87" and int(p["revision"])>=3) or (p["chip"]=="it8712" and int(p["revision"])>=8))),
        "shared_onoff": int("FEAT_FANCTL_ONOFF" in feats),
        "map_shift": 3 if "FEAT_NEW_TEMPMAP" in feats else 0,
        "sources": int(re.search(r"\.num_temp_map\s*=\s*(\d+)", body)[1]),
    }
    for field, value in expected.items():
        if int(p[field]) != value:
            raise SystemExit(f"Capability drift: {p['chip']} {field}: fixture {p[field]}, driver {value}; review change")
# Pin the currently reviewed addressing; a mistaken array change must not change both
# the implementation and its expected values unnoticed.
address_baseline = {
    "IT87_REG_PWM": [0x15,0x16,0x17,0x7f,0xa7,0xaf],
    "IT87_REG_PWM_8665": [0x15,0x16,0x17,0x1e,0x1f,0x92],
    "IT87_REG_PWM_DUTY": [0x63,0x6b,0x73,0x7b,0xa3,0xab],
    "IT87_REG_AUTO_BASE": [0x60,0x68,0x70,0x78,0xa0,0xa8],
    "IT87_H2RAM_G23_PWM": [0x911,0x912,0x913],
    "IT87_H2RAM_G2_V1_PWM": [0x921,0x922,0x923],
    "IT87_H2RAM_G2_VECTOR": [0x950,0x960,0x970],
    "IT87_H2RAM_G3_VECTOR": [0x950,0x980,0x9b0],
    "IT87_IT57XX_VECTOR": [0xc30,0xc60,0xc90,0xcc0],
}
for name, expected in address_baseline.items():
    body = re.search(r"static const u(?:8|16) " + name + r"\[\]\s*=\s*\{(.*?)\}", source, re.S).group(1)
    actual = [int(v, 16) for v in re.findall(r"0x[0-9a-fA-F]+", body)]
    if actual != expected:
        raise SystemExit(f"Address drift: {name}: {actual}; review baseline {expected}")
profile_calls = "\n".join(' matrix("' + p["chip"] + '", ' + ", ".join(p.values()) + ");" for p in profiles)


def function(name):
    match = re.search(r"^static [^\n]+\b" + name + r"\(", source, re.M)
    if not match:
        raise ValueError(name)
    start = source.index("{", match.end())
    depth = 1
    end = start + 1
    while depth:
        depth += (source[end] == "{") - (source[end] == "}")
        end += 1
    return source[match.start():end] + "\n"

# Extract definitions and the exact source functions, not reimplementations.
constants = "\n".join(re.findall(
    r"^#define (?:IT87_SMARTFAN_ENABLE|IT87_PWM_MOD_[A-Z_]+|IT87_H2RAM_(?:BASE_FANS|MAX_FANS|MAX_EXTRA_VECTORS|G2_VECTOR_SIZE|G3_VECTOR_SIZE|MANUAL_TEMP))\s+[^\n]+", source, re.M))
arrays = "\n".join(re.search(r"^static const u(?:8|16) " + name + r"\[\].*?;", source, re.M | re.S).group()
                   for name in ("IT87_REG_PWM", "IT87_REG_PWM_8665", "IT87_REG_PWM_DUTY", "IT87_REG_AUTO_BASE", "IT87_H2RAM_G23_PWM",
                                "IT87_H2RAM_G2_V1_PWM", "IT87_H2RAM_G2_VECTOR", "IT87_H2RAM_G3_VECTOR", "IT87_IT57XX_VECTOR"))
state = source[source.index("\t/* IT879x H2RAM SmartFan state. */"):source.index("\tconst u8 *REG_FAN;")]
curve_state = (source[source.index("#define IT87_CURVE_MAX_REGS"):
                      source.index("struct it87_devices {")] if has_staged else "")
preamble = (f'#define HAS_FAST_DUTY {int(has_fast)}\n'
            f'#define HAS_STAGED {int(has_staged)}\n') + r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <errno.h>
#include <sys/types.h>
typedef uint8_t u8;
typedef uint16_t u16;
#define BIT(n) (1U << (n))
#define GENMASK(h,l) ((BIT((h)+1)-1) & ~(BIT(l)-1))
#define ARRAY_SIZE(a) (sizeof(a)/sizeof((a)[0]))
#define NUM_PWM IT87_H2RAM_MAX_FANS
#define NUM_TEMP 6
#define is_power_of_2(x) ((x) && !((x) & ((x)-1)))
#define __ffs(x) __builtin_ctzl(x)
#define IT87_EXTVEC_B2_ENABLE(nr, vec) (0x212 + (nr)*0x10 + (vec)*4)
#define IT87_EXTVEC_B3_ENABLE(nr) (0x31c + (nr)*0x10)
#define IT87_REG_FAN_MAIN_CTRL 0x13
#define IT87_REG_FAN_CTL 0x14
#define IT87_REG_AUTO_TEMP(nr,i) (IT87_REG_AUTO_BASE[nr]+(i))
#define IT87_REG_AUTO_PWM(nr,i) (IT87_REG_AUTO_BASE[nr]+5+(i))
#define pr_warn(...) fprintf(stderr, __VA_ARGS__)
#define dev_err(dev,...) fprintf(stderr, __VA_ARGS__)
enum chips { it8603, it8606, it8607, it8613, it8620, it8622, it8625, it8628, it8655, it8665, it8686, it8688, it8689, it8696, it8698, it87, it8712, it8716, it8718, it8720, it8721, it8728, it8732, it8736, it8738, it8771, it8772, it8781, it8782, it8783, it8785, it8786, it8790, it8792, it87952, other };
enum it87_h2ram_smartfan_gen {
 IT87_H2RAM_SF_NONE, IT87_H2RAM_SF_G1, IT87_H2RAM_SF_G2, IT87_H2RAM_SF_G3
};
''' + constants + "\n" + arrays + "\n" + curve_state + r'''
struct it87_data {
 enum chips type;
 int revision;
 bool newer, old, onoff, valid;
 u8 has_pwm, has_temp;
 u8 pwm_ctrl[NUM_PWM], pwm_duty[NUM_PWM], pwm_temp_map[NUM_PWM];
 u8 auto_pwm[NUM_PWM][4];
 int auto_temp[NUM_PWM][5];
 u8 fan_ctl, fan_main_ctrl, pwm_temp_map_shift, pwm_temp_map_mask, pwm_num_temp_map;
 const u8 *REG_PWM;
''' + state + r'''
 u8 regs[0x1000];
 int badread, badwrite, fail_once;
 unsigned int reads, writes;
 unsigned int reg_writes[0x1000];
};
#define has_newer_autopwm(d) ((d)->newer)
#define has_old_autopwm(d) ((d)->old)
#define has_fanctl_onoff(d) ((d)->onoff)
static bool mock_gigabyte = true;
static bool gigabyte_platform_valid(void) { return mock_gigabyte; }
struct device { struct it87_data *data; };
struct device_attribute { int dummy; };
struct sensor_device_attribute { struct device_attribute attr; int index; };
struct sensor_device_attribute_2 { struct device_attribute attr; int nr, index; };
#define to_sensor_dev_attr_2(a) ((struct sensor_device_attribute_2 *)(a))
#define to_sensor_dev_attr(a) ((struct sensor_device_attribute *)(a))
#define dev_get_drvdata(dev) ((dev)->data)
static int kstrtol(const char *buf, int base, long *val) {
 char *end; *val = strtol(buf, &end, base); return end == buf ? -EINVAL : 0;
}
static int kstrtoul(const char *buf, int base, unsigned long *val) {
 char *end; *val = strtoul(buf, &end, base); return end == buf ? -EINVAL : 0;
}
static int it87_lock(struct it87_data *data) { (void)data; return 0; }
static void it87_unlock(struct it87_data *data) { (void)data; }
static int rd(struct it87_data *d, u16 r) {
 assert(r < sizeof(d->regs));
 d->reads++;
 if (d->badread == r) return -EIO;
 return d->regs[r];
}
static void wr(struct it87_data *d, u16 r, u8 v) {
 assert(r < sizeof(d->regs));
 d->writes++; d->reg_writes[r]++;
 if (d->badwrite == r) { if (d->fail_once) d->badwrite = -1; return; }
 d->regs[r] = v;
}
#if HAS_STAGED
/* These tests exercise the unchanged override paths with no draft.
 * The separate abstraction test uses the actual commit/recovery functions.
 * Fail rather than silently stub a staged commit in these legacy tests.
 */
static int it87_curve_recover_native(struct it87_data *d, int n) {
 assert(!d->curve_recovery[n].count); return 0;
}
static int it87_curve_commit(struct it87_data *d, int n) {
 (void)d; (void)n; assert(!"Unexpected commit in snapshot-only PWM test"); return -EIO;
}
#endif
'''
names = ("pwm_to_reg", "pwm_from_reg", "temp_map_from_reg", "temp_map_to_reg",
         "it87_h2ram_channel_count", "it87_is_it57xx_channel", "it87_uses_h2ram_vectors",
         "it87_needs_extra_vector_disable", "it87_h2ram_vector_base", "it87_h2ram_write_checked",
         "it87_h2ram_set_smartfan", "it87_h2ram_override_mask", "it87_h2ram_take_control",
         "it87_h2ram_restore_global_snapshot", "it87_h2ram_release_control_if_idle",
         "it87_uses_conventional_override", "it87_has_shared_fan_ctl", "it87_conventional_is_auto",
         "it87_save_conventional_pwm", "it87_write_shared_pwm_bit", "it87_override_shared_pwm_bit",
         "it87_override_pwm_ctrl", "it87_override_pwm_duty", "it87_write_conventional_state",
         "it87_restore_conventional_pwm", "it87_reapply_conventional_pwm",
         "it87_apply_conventional_override", "it87_enable_conventional_auto", "it87_h2ram_pwm_feedback",
         "it87_h2ram_curve_size", "it87_h2ram_private_temp", "it87_h2ram_read_curve",
         "it87_h2ram_write_curve", "it87_h2ram_physical_source", "it87_h2ram_flat_curve",
         "it87_h2ram_set_manual", "it87_h2ram_restore_vector", "it87_disable_extra_vectors",
         "it87_restore_extra_vectors", "it87_restore_overrides_to_firmware", "it87_reapply_overrides",
         "it87_update_pwm_ctrl", "pwm_mode", "check_trip_points", "set_pwm_enable", "set_pwm", "set_pwm_temp_map", "set_auto_pwm")
if has_fast:
    pos = names.index("it87_h2ram_set_manual") + 1
    names = names[:pos] + ("it87_h2ram_update_manual_duty",) + names[pos:]
tests = r'''
static void init(struct it87_data *d) {
 memset(d, 0, sizeof(*d)); d->newer = true; d->REG_PWM = IT87_REG_PWM;
 d->has_pwm = 0x7f; d->has_temp = 63; d->pwm_num_temp_map = 7; d->pwm_temp_map_mask = 7;
 d->badread = d->badwrite = -1; d->read = rd; d->write = wr;
 d->regs[IT87_SMARTFAN_ENABLE] = 0xa1;
}
static ssize_t mode(struct it87_data *d, int n, int m) {
 struct device dev = {d}; struct sensor_device_attribute a = {{0}, n};
 char str[8]; snprintf(str, sizeof(str), "%d", m);
 return set_pwm_enable(&dev, &a.attr, str, strlen(str));
}
static ssize_t duty(struct it87_data *d, int n, int v) {
 struct device dev = {d}; struct sensor_device_attribute a = {{0}, n};
 char str[8]; snprintf(str, sizeof(str), "%d", v);
 return set_pwm(&dev, &a.attr, str, strlen(str));
}
static void seed(struct it87_data *d, int n, u8 select) {
 u16 b = it87_h2ram_vector_base(d,n);
 for (int i=0; i<it87_h2ram_curve_size(d); i++) d->regs[b+i] = 0xa0+i;
 d->regs[b] = select; d->regs[b+1] = 40;
 d->regs[b+2] = 20; d->regs[b+3] = 60; d->regs[b+4] = 111;
 u16 t = it87_h2ram_private_temp(d,n);
 if (t) d->regs[t] = 73+n;
 if (n < 3) d->regs[it87_h2ram_pwm_feedback(d,n)] = 100+n;
 d->h2ram_pwm_mode[n] = 2;
}
static void flat(struct it87_data *d, int n, int v, int source) {
 u16 b = it87_h2ram_vector_base(d,n);
 assert(d->regs[b] == source && d->regs[b+1] == 0);
 assert(d->regs[b+2] == 0 && d->regs[b+3] == 127 && d->regs[b+4] == v);
 if (source == 15) assert(d->regs[it87_h2ram_private_temp(d,n)] == 25);
 if (d->h2ram_sf_gen == IT87_H2RAM_SF_G2) {
  assert(d->regs[b+5] == 0x80);
  for (int i=0;i<3;i++) assert(d->regs[b+6+2*i]==127 && d->regs[b+7+2*i]==0);
 } else {
  assert(d->regs[b+5]==0 && d->regs[b+6]==0xa0);
  for(int i=0;i<9;i++) {
   int o=b+7+i*4;
   assert(d->regs[o]==127 && d->regs[o+2]==0);
   if (!HAS_FAST_DUTY || source != 15) assert(d->regs[o+1]==v);
   assert((d->regs[o+3]&15)==0);
  }
 }
}
static void secondary(int gen, int minor, int ext, int ext_fans) {
 printf("RUN H2RAM generation=%d minor=%d extension=%d fans=%d\n",gen,minor,ext,ext_fans); fflush(stdout);
 struct it87_data d; init(&d);
 d.h2ram_sf_gen=gen; d.h2ram_g2_minor=minor;
 d.it57xx_version=ext; d.it57xx_fans=ext_fans;
 int count=it87_h2ram_channel_count(&d);
 for(int n=0;n<count;n++) {
  // An independent address fixture, including all four V2 private bytes.
  assert(it87_h2ram_private_temp(&d,n)==(n<3?0x90b+n:0xc04+n-3));
  seed(&d,n,n>=3 && n%2?0x4f:0x4e);
 }
 // All shared physical temperature mirrors are invalid; private control is independent.
 for(int j=0;j<9;j++) d.regs[0x902+j]=j%2?0x80:0;
 u8 orig[sizeof(d.regs)]; memcpy(orig,d.regs,sizeof(orig));
 for(int n=0;n<count;n++) {
  assert(mode(&d,n,1)>0);
  int src = 15;
  flat(&d,n,n<3?100+n:111,src);
  for(int v=0;v<=255;v++) {
   u16 b=it87_h2ram_vector_base(&d,n);
   u8 expected[sizeof(d.regs)]; memcpy(expected,d.regs,sizeof(expected));
   bool changed=expected[b+4]!=v;
   unsigned int reads=d.reads, writes=d.writes;
   expected[b+4]=v;
   assert(duty(&d,n,v)>0 && pwm_mode(&d,n)==1);
   if(HAS_FAST_DUTY && src==15) {
    assert(d.reads-reads==(changed?4:3));
    assert(d.writes-writes==(changed?1:0));
    assert(!memcmp(expected,d.regs,sizeof(expected)));
   }
   flat(&d,n,v,src);
   it87_update_pwm_ctrl(&d,n);
   assert(d.pwm_duty[n]==v);
  }
  assert(duty(&d,n,64)>0); flat(&d,n,64,src);
  assert(mode(&d,n,0)>0); flat(&d,n,255,src);
  assert(duty(&d,n,90)==-EBUSY);
  assert(mode(&d,n,1)>0); assert(duty(&d,n,192)>0);
  flat(&d,n,192,src);
 }
 assert(d.pwm_override_mask==BIT(count)-1);
 assert(!it87_restore_overrides_to_firmware(&d,false));
 assert(!memcmp(orig,d.regs,sizeof(orig)));
 assert(!it87_reapply_overrides(&d));
 for(int n=0;n<count;n++) flat(&d,n,192,15);
 for(int n=0;n<count;n++) {
  assert(mode(&d,n,2)>0);
  u16 b=it87_h2ram_vector_base(&d,n);
  assert(!memcmp(&orig[b],&d.regs[b],it87_h2ram_curve_size(&d)));
  u16 t=it87_h2ram_private_temp(&d,n);
  if(t) assert(d.regs[t]==orig[t]);
  if(n+1<count) flat(&d,n+1,192,15);
 }
 assert(!d.pwm_override_mask && !d.h2ram_smartfan_orig_valid);
 assert(!memcmp(orig,d.regs,sizeof(orig)));
 // Reverse release order and a complete release via the unload helper.
 for(int order=0;order<2;order++) {
  for(int n=0;n<count;n++)
   assert(mode(&d,n,1)>0 && duty(&d,n,64+16*n)>0);
  if(order==0) {
   for(int n=count-1;n>=0;n--) {
    assert(mode(&d,n,2)>0);
    for(int k=0;k<n;k++) flat(&d,k,64+16*k,15);
   }
  } else assert(!it87_restore_overrides_to_firmware(&d,true));
  assert(!d.pwm_override_mask && !d.h2ram_smartfan_orig_valid);
  assert(!memcmp(orig,d.regs,sizeof(orig)));
 }
 printf("PASS H2RAM generation=%d minor=%d extension=%d channels=%d\n",gen,minor,ext,count);
}
#if HAS_FAST_DUTY
static void v2_fast_faults(void) {
 struct it87_data d;
 for(int n=3;n<7;n++) {
  init(&d); d.h2ram_sf_gen=IT87_H2RAM_SF_G3;
  d.it57xx_version=2; d.it57xx_fans=4;
  for(int k=0;k<7;k++) seed(&d,k,0x4f);
  for(int k=0;k<9;k++) d.regs[0x902+k]=0x80;
  u16 b=it87_h2ram_vector_base(&d,n), t=0xc04+n-3;
  u8 orig[sizeof(d.regs)], active[sizeof(d.regs)];
  memcpy(orig,d.regs,sizeof(orig));
  d.badread=t;
  assert(mode(&d,n,1)==-EIO && !d.writes && !d.pwm_override_mask);
  d.badread=-1; d.badwrite=t; d.fail_once=1;
  assert(mode(&d,n,1)==-EIO && !d.pwm_override_mask);
  assert(!memcmp(orig,d.regs,sizeof(orig)));
  assert(mode(&d,n,1)>0 && d.h2ram_manual_flat[n]);
  assert(d.regs[t]==25);
  memcpy(active,d.regs,sizeof(active));
  unsigned reads=d.reads,writes=d.writes;
  assert(duty(&d,n,192)>0);
  assert(d.reads-reads==4 && d.writes-writes==1);
  active[b+4]=192;
  assert(!memcmp(active,d.regs,sizeof(active)));
  d.badwrite=b+4; d.fail_once=1;
  assert(duty(&d,n,64)==-EIO && d.pwm_override_duty[n]==192);
  assert(!memcmp(active,d.regs,sizeof(active)));
  // Revalidate the private temperature and selected source.
  d.regs[t]=35; assert(duty(&d,n,64)>0 && d.regs[t]==25);
  d.regs[b]=2; assert(duty(&d,n,96)>0 && d.regs[b]==15);
  assert(!it87_restore_overrides_to_firmware(&d,false));
  assert(!memcmp(orig,d.regs,sizeof(orig)));
  assert(!it87_reapply_overrides(&d) && d.h2ram_manual_flat[n]);
  assert(mode(&d,n,2)>0 && !memcmp(orig,d.regs,sizeof(orig)));
 }
 puts("PASS IT57xx V2: private address isolation, I/O counts, faults, resume and restoration");
}
static void fast_duty_checks(void) {
 struct it87_data d; init(&d); d.h2ram_sf_gen=IT87_H2RAM_SF_G3;
 seed(&d,0,0x4e); seed(&d,1,0x48);
 u16 b=it87_h2ram_vector_base(&d,0), t=it87_h2ram_private_temp(&d,0);
 u8 orig[sizeof(d.regs)], active[sizeof(d.regs)];
 memcpy(orig,d.regs,sizeof(orig));
 assert(mode(&d,0,1)>0 && d.h2ram_manual_flat[0]);
 for(int j=0;j<9;j++) assert(d.regs[b+8+4*j]==100);
 assert(mode(&d,1,1)>0);
 memcpy(active,d.regs,sizeof(active));
 unsigned int reads=d.reads, writes=d.writes;
 assert(duty(&d,0,192)>0);
 assert(d.reads-reads==4 && d.writes-writes==1);
 active[b+4]=192;
 assert(!memcmp(active,d.regs,sizeof(active)));
 // A failed single-byte write must not change the requested duty or snapshot.
 d.badwrite=b+4; d.fail_once=1;
 assert(duty(&d,0,64)==-EIO && d.pwm_override_duty[0]==192);
 assert(!memcmp(active,d.regs,sizeof(active)));
 assert(d.h2ram_manual_flat[0]);
 d.badread=t; assert(duty(&d,0,64)==-EIO);
 assert(!memcmp(active,d.regs,sizeof(active))); d.badread=-1;
 // If the private byte or source is changed, perform complete programming.
 d.regs[t]=35;
 assert(duty(&d,0,64)>0 && d.regs[t]==25 && d.h2ram_manual_flat[0]);
 for(int j=0;j<9;j++) assert(d.regs[b+8+4*j]==64);
 d.regs[b]=2;
 assert(duty(&d,0,96)>0 && d.regs[b]==15);
 for(int j=0;j<9;j++) assert(d.regs[b+8+4*j]==96);
 // A failed release invalidates the fast path; the next write reprograms.
 d.badwrite=b+1; d.fail_once=0;
 assert(mode(&d,0,2)==-EIO && !d.h2ram_manual_flat[0]);
 d.badwrite=-1; assert(duty(&d,0,128)>0 && d.h2ram_manual_flat[0]);
 for(int j=0;j<9;j++) assert(d.regs[b+8+4*j]==128);
 // Resume must redo the entire curve, not use a stale fast-path flag.
 assert(!it87_restore_overrides_to_firmware(&d,false));
 assert(!d.h2ram_manual_flat[0] && !d.h2ram_manual_flat[1]);
 assert(!memcmp(orig,d.regs,sizeof(orig)));
 assert(!it87_reapply_overrides(&d));
 assert(d.h2ram_manual_flat[0] && d.h2ram_manual_flat[1]);
 for(int j=0;j<9;j++) assert(d.regs[b+8+4*j]==128);
 assert(mode(&d,0,2)>0 && mode(&d,1,2)>0);
 assert(!memcmp(orig,d.regs,sizeof(orig)));
 puts("PASS H2RAM fast duty: exact register updates, read/write counts, fallback, fault handling and resume");
}
#endif
static void faults(void) {
 struct it87_data d; init(&d); d.h2ram_sf_gen=IT87_H2RAM_SF_G2;
 seed(&d,0,0x40); u8 orig[sizeof(d.regs)]; memcpy(orig,d.regs,sizeof(orig));
 d.badread=0x952; assert(mode(&d,0,1)==-EIO && !d.writes && !d.pwm_override_mask);
 d.badread=-1; d.badwrite=0x955; d.fail_once=1;
 assert(mode(&d,0,1)==-EIO && !d.pwm_override_mask);
 assert(!memcmp(orig,d.regs,sizeof(orig)));
 assert(mode(&d,0,1)>0); d.badwrite=0x954; d.fail_once=1;
 assert(duty(&d,0,192)==-EIO); flat(&d,0,100,15);
 d.badwrite=0x955; d.fail_once=0;
 assert(mode(&d,0,2)==-EIO && d.pwm_override_mask==1 && d.h2ram_vector_saved[0]);
 d.badwrite=-1; assert(mode(&d,0,2)>0);
 assert(!memcmp(orig,d.regs,sizeof(orig)));
 // An unknown extension profile has no private mapping (defensive fallback).
 init(&d); d.h2ram_sf_gen=IT87_H2RAM_SF_G3; d.it57xx_version=3; d.it57xx_fans=4;
 seed(&d,3,0xf0); d.regs[0x902]=0x80;
 assert(!it87_h2ram_private_temp(&d,3));
 assert(mode(&d,3,0)==-ENODATA && !d.writes && !d.pwm_override_mask);
 // Prior SmartFan was off: shared enable and all original bits restored on last release.
 init(&d); d.h2ram_sf_gen=IT87_H2RAM_SF_G3; d.regs[0x947]=0xa0; seed(&d,0,0xff); seed(&d,1,0x48);
 memcpy(orig,d.regs,sizeof(orig));
 assert(mode(&d,0,0)>0 && d.regs[0x947]==0xa1);
 assert(mode(&d,1,1)>0 && mode(&d,0,2)>0 && d.regs[0x947]==0xa1);
 assert(mode(&d,1,2)>0 && !memcmp(orig,d.regs,sizeof(orig)));
}
static void native(enum chips type,int rev) {
 struct it87_data d; init(&d); d.type=type; d.revision=rev;
 int n=1; u16 b=IT87_REG_PWM[n], r=IT87_REG_PWM_DUTY[n];
 d.regs[b]=0xe5; d.regs[r]=114;
 for(int i=0;i<3;i++) d.regs[IT87_EXTVEC_B2_ENABLE(n,i)]=0xa3+i;
 d.regs[IT87_EXTVEC_B3_ENABLE(n)]=0xff;
 u8 orig[sizeof(d.regs)]; memcpy(orig,d.regs,sizeof(orig));
 assert(mode(&d,n,1)>0 && d.regs[b]==0x65);
 assert(duty(&d,n,255)>0 && pwm_mode(&d,n)==1);
 for(int i=0;i<3;i++) assert(d.regs[IT87_EXTVEC_B2_ENABLE(n,i)]==
   (it87_needs_extra_vector_disable(&d)?0x23+i:0xa3+i));
 assert(mode(&d,n,0)>0 && duty(&d,n,64)==-EBUSY);
 assert(mode(&d,n,1)>0 && duty(&d,n,64)>0 && d.regs[r]==64);
 assert(!it87_restore_overrides_to_firmware(&d,false));
 assert(!memcmp(orig,d.regs,sizeof(orig)));
 assert(!it87_reapply_overrides(&d) && d.regs[r]==64);
 // A resume or sysfs refresh reads the aliased manual duty as Start PWM.
 it87_update_pwm_ctrl(&d,n);
 assert(d.auto_pwm[n][0]==64);
 assert(mode(&d,n,2)>0 && !memcmp(orig,d.regs,sizeof(orig)));
 // The cache must reflect the saved firmware Start PWM immediately.
 assert(d.auto_pwm[n][0]==114);
 // Repeat for full-speed override, also used across suspend.
 assert(mode(&d,n,0)>0 && d.regs[r]==255);
 assert(!it87_restore_overrides_to_firmware(&d,false));
 assert(!it87_reapply_overrides(&d) && d.regs[r]==255);
 it87_update_pwm_ctrl(&d,n);
 assert(d.auto_pwm[n][0]==255);
 assert(mode(&d,n,2)>0 && !memcmp(orig,d.regs,sizeof(orig)));
 assert(d.auto_pwm[n][0]==114);
 // Auto fallback from BIOS manual/no snapshot uses the current start PWM.
 d.regs[b]=0x65; d.regs[r]=125; assert(mode(&d,n,2)>0);
 assert(d.regs[b]==0xe5 && d.regs[r]==125);
}
/* G1 uses per-channel conventional EC control and a shared SmartFan bit. */
static void g1(void) {
 struct it87_data d; init(&d); d.h2ram_sf_gen=IT87_H2RAM_SF_G1;
 d.onoff=true;
 d.regs[IT87_REG_FAN_CTL]=0xb0;
 d.regs[IT87_REG_FAN_MAIN_CTRL]=0xa7;
 for (int n=0;n<3;n++) {
  d.regs[IT87_REG_PWM[n]]=0xe1;
  d.regs[IT87_REG_PWM_DUTY[n]]=114+n;
 }
 u8 orig[sizeof(d.regs)]; memcpy(orig,d.regs,sizeof(orig));
 for (int order=0;order<2;order++) {
  assert(mode(&d,0,1)>0 && duty(&d,0,64)>0);
  assert(d.regs[IT87_SMARTFAN_ENABLE]==0xa0);
  assert(mode(&d,1,0)>0);
  assert(pwm_mode(&d,0)==1 && pwm_mode(&d,1)==0);
  assert((d.regs[IT87_REG_FAN_MAIN_CTRL]&7)==5);
  assert((d.regs[IT87_REG_FAN_CTL]&7)==2);
  assert(!it87_restore_overrides_to_firmware(&d,false));
  assert(!memcmp(orig,d.regs,sizeof(orig)));
  assert(!it87_reapply_overrides(&d));
  assert(d.regs[IT87_REG_PWM_DUTY[0]]==64);
  assert(d.regs[IT87_SMARTFAN_ENABLE]==0xa0);
  assert(mode(&d,order,2)>0);
  assert(d.regs[IT87_SMARTFAN_ENABLE]==0xa0);
  assert(mode(&d,1-order,2)>0);
  assert(!memcmp(orig,d.regs,sizeof(orig)));
 }
}
static ssize_t source_map(struct it87_data *d, int n, int v) {
 struct device dev = {d}; struct sensor_device_attribute a = {{0}, n};
 char str[16]; snprintf(str, sizeof(str), "%d", HAS_STAGED && v > 0 ? (int)BIT(v-1) : v);
 return set_pwm_temp_map(&dev,&a.attr,str,strlen(str));
}
static ssize_t start_pwm(struct it87_data *d, int n, int v) {
 struct device dev = {d}; struct sensor_device_attribute_2 a = {{0}, n, 0};
 char str[8]; snprintf(str, sizeof(str), "%d", v);
 return set_auto_pwm(&dev,&a.attr,str,strlen(str));
}
static void legacy(bool shared) {
 struct it87_data d; init(&d); d.type=other;
 d.newer=false; d.old=true; d.onoff=shared; d.has_pwm=7;
 d.pwm_num_temp_map=3; d.pwm_temp_map_mask=3;
 d.regs[IT87_REG_FAN_CTL]=0xb0; d.regs[IT87_REG_FAN_MAIN_CTRL]=0xa7;
 for(int n=0;n<3;n++) {
  d.regs[IT87_REG_PWM[n]]=0x82; d.regs[IT87_REG_PWM_DUTY[n]]=0x5a;
 }
 u8 orig[sizeof(d.regs)]; memcpy(orig,d.regs,sizeof(orig));
 // Legacy auto accepts staged manual duty without touching hardware.
 assert(duty(&d,0,64)>0 && !d.writes);
 assert(mode(&d,0,1)>0 && d.regs[IT87_REG_PWM[0]]==32);
 assert(duty(&d,0,255)>0 && d.regs[IT87_REG_PWM[0]]==127 && pwm_mode(&d,0)==1);
 assert(duty(&d,0,64)>0 && mode(&d,1,0)>0);
 if(shared) {
  assert((d.regs[IT87_REG_FAN_MAIN_CTRL]&7)==5);
  assert((d.regs[IT87_REG_FAN_CTL]&7)==2);
  assert(d.regs[IT87_REG_PWM[1]]==0x82);
 } else assert(d.regs[IT87_REG_PWM[1]]==127);
 assert(pwm_mode(&d,1)==0 && duty(&d,1,90)==-EBUSY);
 assert(!it87_restore_overrides_to_firmware(&d,false));
 assert(!memcmp(orig,d.regs,sizeof(orig)));
 assert(!it87_reapply_overrides(&d));
 assert(d.regs[IT87_REG_PWM[0]]==32 && pwm_mode(&d,0)==1);
 assert(mode(&d,1,2)>0 && d.regs[IT87_REG_PWM[0]]==32);
 assert(mode(&d,0,2)>0 && !memcmp(orig,d.regs,sizeof(orig)));
 // Repeat in the other release order, including full -> manual.
 assert(mode(&d,1,0)>0 && mode(&d,0,1)>0 && duty(&d,0,192)>0);
 assert(mode(&d,1,1)>0 && duty(&d,1,128)>0);
 assert(mode(&d,0,2)>0 && d.regs[IT87_REG_PWM[1]]==64);
 assert(mode(&d,1,2)>0 && !memcmp(orig,d.regs,sizeof(orig)));
 for(int n=0;n<3;n++) assert(!d.reg_writes[IT87_REG_PWM_DUTY[n]]);
 // Direct write to a BIOS-manual channel must be snapshotted too.
 d.regs[IT87_REG_PWM[0]]=37;
 memcpy(orig,d.regs,sizeof(orig));
 assert(duty(&d,0,128)>0 && d.regs[IT87_REG_PWM[0]]==64);
 assert(!it87_restore_overrides_to_firmware(&d,false) && !memcmp(orig,d.regs,sizeof(orig)));
 assert(!it87_reapply_overrides(&d) && d.regs[IT87_REG_PWM[0]]==64);
 assert(!it87_restore_overrides_to_firmware(&d,true) && !memcmp(orig,d.regs,sizeof(orig)));
 assert(!d.pwm_override_mask);
 // Explicit manual -> auto uses the selected temperature, not duty bits.
 assert(source_map(&d,0,3)>0 && mode(&d,0,2)>0);
 assert(d.regs[IT87_REG_PWM[0]]==0x82);
 // Explicit source and independent automatic PWM point edits survive release.
 assert(mode(&d,0,1)>0 && duty(&d,0,64)>0);
 assert(source_map(&d,0,2)>0 && d.regs[IT87_REG_PWM[0]]==32);
 assert(start_pwm(&d,0,24)>0 && d.regs[IT87_REG_AUTO_PWM(0,0)]==12);
 assert(mode(&d,0,2)>0 && d.regs[IT87_REG_PWM[0]]==0x81);
 assert(d.regs[IT87_REG_AUTO_PWM(0,0)]==12);
}
static void conventional_edges(void) {
 struct it87_data d; init(&d); d.type=other; d.onoff=true; d.has_pwm=3;
 u16 b=IT87_REG_PWM[0], r=IT87_REG_PWM_DUTY[0];
 d.regs[b]=0x83; d.regs[r]=90;
 d.regs[IT87_REG_FAN_CTL]=0xb0; d.regs[IT87_REG_FAN_MAIN_CTRL]=0xa7;
 // Already automatic with inconsistent trip points: no transition needed.
 d.regs[IT87_REG_AUTO_TEMP(0,0)]=60; d.regs[IT87_REG_AUTO_TEMP(0,1)]=20;
 assert(mode(&d,0,2)>0 && !d.writes);
 // Do not validate/rebuild firmware's saved curve when restoring it.
 assert(mode(&d,0,1)>0 && duty(&d,0,128)>0);
 assert(start_pwm(&d,0,80)==-EBUSY);
 assert(source_map(&d,0,5)>0 && (d.regs[b]&7)==4);
 assert(mode(&d,0,2)>0 && d.regs[b]==0x84 && d.regs[r]==90);
 assert(d.auto_pwm[0][0]==90);
 // Full-speed on/off mode never modifies Start PWM; explicit edit is legal.
 assert(mode(&d,0,0)>0 && d.regs[r]==90);
 assert(start_pwm(&d,0,111)>0 && d.regs[r]==111);
 // Preserve sibling and non-PWM shared bits changed after acquisition.
 d.regs[IT87_REG_FAN_CTL] ^= 0x40;
 d.regs[IT87_REG_FAN_MAIN_CTRL] ^= 0x02;
 assert(mode(&d,0,2)>0 && d.regs[r]==111);
 assert(d.regs[IT87_REG_FAN_CTL]==0xf0 && d.regs[IT87_REG_FAN_MAIN_CTRL]==0xa5);
 // Direct write in BIOS manual mode snapshots before the first write.
 d.regs[b]=4;
 assert(duty(&d,0,64)>0 && d.regs[r]==64);
 assert(mode(&d,0,2)==-EINVAL && d.pwm_state_saved[0]);
 // Explicit nonautomatic -> auto validates trip points.
 d.regs[IT87_REG_AUTO_TEMP(0,0)]=10;
 d.regs[IT87_REG_AUTO_TEMP(0,1)]=20;
 d.regs[IT87_REG_AUTO_TEMP(0,2)]=40;
 assert(mode(&d,0,2)>0 && d.regs[b]==0x84 && d.regs[r]==111);
 // A direct write cannot overwrite firmware's Start PWM.
 assert(duty(&d,0,192)==-EBUSY && d.regs[r]==111);
 assert(mode(&d,0,1)>0);
 d.regs[b]|=0x80;
 assert(duty(&d,0,192)==-EBUSY && d.regs[r]==111);
 assert(mode(&d,0,2)>0);
 // Disabled channels and sleep-restored hardware are not writable.
 unsigned before=d.writes;
 assert(mode(&d,2,1)==-EINVAL && duty(&d,2,64)==-EINVAL);
 assert(mode(&d,-1,1)==-EINVAL && duty(&d,7,64)==-EINVAL);
 d.suspend_defaults_restored=true;
 assert(mode(&d,0,1)==-EBUSY && duty(&d,0,64)==-EBUSY);
 assert(source_map(&d,0,2)==-EBUSY && start_pwm(&d,0,64)==-EBUSY);
 assert(d.writes==before);
}
static void alternative_registers(void) {
 struct it87_data d; init(&d); d.REG_PWM=IT87_REG_PWM_8665; d.has_pwm=0x3f;
 d.type=other; d.onoff=true;
 d.regs[IT87_REG_FAN_CTL]=0xb0; d.regs[IT87_REG_FAN_MAIN_CTRL]=0xa7;
 for(int n=0;n<6;n++) {
  d.regs[d.REG_PWM[n]]=0x83; d.regs[IT87_REG_PWM_DUTY[n]]=70+n;
 }
 u8 orig[sizeof(d.regs)]; memcpy(orig,d.regs,sizeof(orig));
 for(int n=0;n<6;n++) {
  assert(mode(&d,n,1)>0 && duty(&d,n,64+16*n)>0);
  assert(d.regs[d.REG_PWM[n]]==3 && d.regs[IT87_REG_PWM_DUTY[n]]==64+16*n);
 }
 assert(mode(&d,5,0)>0 && d.regs[IT87_REG_PWM_DUTY[5]]==255);
 assert(!it87_restore_overrides_to_firmware(&d,false) && !memcmp(orig,d.regs,sizeof(orig)));
 assert(!it87_reapply_overrides(&d) && d.regs[IT87_REG_PWM_DUTY[5]]==255);
 for(int n=5;n>=0;n--) assert(mode(&d,n,2)>0);
 assert(!memcmp(orig,d.regs,sizeof(orig)));
 // 7-bit chip without automatic-curve register support.
 init(&d); d.newer=false; d.old=false; d.has_pwm=1;
 d.regs[d.REG_PWM[0]]=0x81;
 assert(mode(&d,0,0)>0 && d.regs[d.REG_PWM[0]]==127);
 assert(mode(&d,0,2)>0 && d.regs[d.REG_PWM[0]]==0x81);
 assert(!d.reg_writes[IT87_REG_PWM_DUTY[0]]);
}
/* Test each declared chip with independent fixtures and all exposed channels. */
static void matrix(const char *name, enum chips type, int rev, int channels, int duty8,
                   int old, int shared, int shift, int sources, int alt,
                   int gb, int vectors) {
 struct it87_data d;
 mock_gigabyte=gb;
 printf("RUN %s rev=%d gigabyte=%d\n", name, rev, gb); fflush(stdout);
 for (int sparse=0;sparse<2;sparse++) {
  init(&d);
  d.type=type; d.revision=rev; d.newer=duty8; d.old=old; d.onoff=shared;
  d.REG_PWM=alt?IT87_REG_PWM_8665:IT87_REG_PWM;
  d.has_pwm=(BIT(channels)-1)&(sparse?0x55:0xff);
  int mapped_sources=HAS_STAGED && sources>NUM_TEMP?NUM_TEMP:sources;
  d.pwm_num_temp_map=sources; d.pwm_temp_map_shift=shift; d.pwm_temp_map_mask=shift?7:3;
  assert(it87_needs_extra_vector_disable(&d)==vectors);
  for(unsigned r=0;r<sizeof(d.regs);r++) d.regs[r]=(r*13+0x37)&255;
  d.regs[IT87_REG_FAN_CTL]=0xb0; d.regs[IT87_REG_FAN_MAIN_CTRL]=0xa7;
  d.fan_main_ctrl=0xa7; d.fan_ctl=0xb0;
  for(int n=0;n<channels;n++) {
   d.regs[d.REG_PWM[n]]=0x80|((mapped_sources-1)<<shift);
   d.regs[IT87_REG_PWM_DUTY[n]]=71+n;
   for(int i=0;i<3;i++) d.regs[IT87_EXTVEC_B2_ENABLE(n,i)]=0xa3+i;
   d.regs[IT87_EXTVEC_B3_ENABLE(n)]=0xff;
   it87_update_pwm_ctrl(&d,n);
  }
  u8 orig[sizeof(d.regs)], expected[sizeof(d.regs)], active[sizeof(d.regs)];
  memcpy(orig,d.regs,sizeof(orig));
  for(int n=0;n<channels;n++) {
   unsigned before=d.writes;
   if(!(d.has_pwm & BIT(n))) {
    assert(mode(&d,n,1)==-EINVAL && duty(&d,n,64)==-EINVAL);
    assert(d.writes==before);
    continue;
   }
   assert(pwm_mode(&d,n)==2);
   assert(mode(&d,n,2)>0 && d.writes==before);
   assert(duty(&d,n,-1)==-EINVAL && duty(&d,n,256)==-EINVAL);
   assert(mode(&d,n,3)==-EINVAL && d.writes==before);
   if(duty8) assert(duty(&d,n,64)==-EBUSY && d.writes==before);
   else assert(duty(&d,n,64)>0 && d.writes==before);
   assert(mode(&d,n,1)>0);
   memcpy(expected,orig,sizeof(orig));
   if(vectors) {
    for(int i=0;i<3;i++) expected[IT87_EXTVEC_B2_ENABLE(n,i)] &= 0x7f;
    expected[IT87_EXTVEC_B3_ENABLE(n)] &= 0xc0;
   }
   if(duty8) expected[d.REG_PWM[n]] &= 0x7f;
   for(int v=0;v<=255;v++) {
    int raw=duty8?v:v/2;
    assert(duty(&d,n,v)>0 && pwm_mode(&d,n)==1);
    expected[duty8?IT87_REG_PWM_DUTY[n]:d.REG_PWM[n]]=raw;
    assert(!memcmp(expected,d.regs,sizeof(expected)));
    it87_update_pwm_ctrl(&d,n);
    assert(d.pwm_duty[n]==raw);
    assert(pwm_from_reg(&d,d.pwm_duty[n])==(duty8?v:(v&~1)));
   }
   // Full override is a separate mode, even if manual 255 is requested.
   assert(duty(&d,n,64)>0);
   expected[duty8?IT87_REG_PWM_DUTY[n]:d.REG_PWM[n]]=duty8?64:32;
   assert(mode(&d,n,0)>0 && pwm_mode(&d,n)==0 && duty(&d,n,90)==-EBUSY);
   if(!(shared && n<3))
    expected[duty8?IT87_REG_PWM_DUTY[n]:d.REG_PWM[n]]=duty8?255:127;
   if(shared && n<3) {
    expected[IT87_REG_FAN_CTL] |= BIT(n);
    expected[IT87_REG_FAN_MAIN_CTRL] &= ~BIT(n);
   }
   assert(!memcmp(expected,d.regs,sizeof(expected)));
   assert(!it87_restore_overrides_to_firmware(&d,false) && !memcmp(orig,d.regs,sizeof(orig)));
   assert(!it87_reapply_overrides(&d) && !memcmp(expected,d.regs,sizeof(expected)));
   assert(mode(&d,n,2)>0 && !d.pwm_override_mask && !memcmp(orig,d.regs,sizeof(orig)));
   if(duty8) assert(d.auto_pwm[n][0]==orig[IT87_REG_PWM_DUTY[n]]);
   // Explicit temperature selection is not lost on release.
   assert(mode(&d,n,1)>0 && duty(&d,n,96)>0);
   before=d.writes;
   assert(source_map(&d,n,0)==-EINVAL && source_map(&d,n,sources+1)==-EINVAL);
   assert(d.writes==before);
   assert(source_map(&d,n,1)>0 && mode(&d,n,2)>0);
   memcpy(expected,orig,sizeof(orig));
   expected[d.REG_PWM[n]] &= ~(d.pwm_temp_map_mask << shift);
   assert(!memcmp(expected,d.regs,sizeof(expected)));
   assert(source_map(&d,n,mapped_sources)>0 && !memcmp(orig,d.regs,sizeof(orig)));
   if(mapped_sources<sources) assert(source_map(&d,n,sources)==-EINVAL);
   // Direct write to a firmware-manual channel also creates an ownership snapshot.
   d.regs[d.REG_PWM[n]] &= 0x7f;
   if(!duty8) d.regs[d.REG_PWM[n]]=41;
   memcpy(expected,d.regs,sizeof(expected));
   assert(duty(&d,n,64)>0 && pwm_mode(&d,n)==1);
   assert(!it87_restore_overrides_to_firmware(&d,true) && !memcmp(expected,d.regs,sizeof(expected)));
   d.regs[d.REG_PWM[n]]=orig[d.REG_PWM[n]];
   it87_update_pwm_ctrl(&d,n);
  }
  // All channels concurrently owned, manual/full mixed. Release in both orders.
  for(int order=0;order<2;order++) {
   for(int n=0;n<channels;n++) if(d.has_pwm & BIT(n)) {
    assert(mode(&d,n,1)>0 && duty(&d,n,64+n*16)>0);
    if(n%2) assert(mode(&d,n,0)>0);
   }
   assert(d.pwm_override_mask==d.has_pwm);
   memcpy(active,d.regs,sizeof(active));
   assert(!it87_restore_overrides_to_firmware(&d,false) && !memcmp(orig,d.regs,sizeof(orig)));
   d.suspend_defaults_restored=true;
   unsigned before=d.writes;
   for(int n=0;n<channels;n++) if(d.has_pwm & BIT(n))
    assert(mode(&d,n,1)==-EBUSY && duty(&d,n,64)==-EBUSY);
   assert(d.writes==before);
   d.suspend_defaults_restored=false;
   assert(!it87_reapply_overrides(&d) && !memcmp(active,d.regs,sizeof(active)));
   for(int j=0;j<channels;j++) {
    int n=order?channels-1-j:j;
    if(!(d.has_pwm & BIT(n))) continue;
    assert(mode(&d,n,2)>0);
    assert(d.regs[d.REG_PWM[n]]==orig[d.REG_PWM[n]]);
    if(duty8) assert(d.regs[IT87_REG_PWM_DUTY[n]]==orig[IT87_REG_PWM_DUTY[n]]);
    for(int k=0;k<channels;k++) if(d.pwm_override_mask & BIT(k)) {
     assert(d.regs[d.REG_PWM[k]]==active[d.REG_PWM[k]]);
     if(duty8) assert(d.regs[IT87_REG_PWM_DUTY[k]]==active[IT87_REG_PWM_DUTY[k]]);
     if(shared && k<3)
      assert(!((d.regs[IT87_REG_FAN_MAIN_CTRL]^active[IT87_REG_FAN_MAIN_CTRL])&BIT(k)));
    }
   }
   assert(!d.pwm_override_mask && !memcmp(orig,d.regs,sizeof(orig)));
  }
  // Simulate module removal from active ownership (not actual kernel unload).
  for(int n=0;n<channels;n++) if(d.has_pwm & BIT(n))
   assert(mode(&d,n,1)>0 && duty(&d,n,96)>0);
  assert(!it87_restore_overrides_to_firmware(&d,true));
  assert(!d.pwm_override_mask && !memcmp(orig,d.regs,sizeof(orig)));
  if(!duty8) for(int n=0;n<channels;n++) assert(!d.reg_writes[IT87_REG_PWM_DUTY[n]]);
  for(int n=channels;n<NUM_PWM;n++)
   assert(mode(&d,n,1)==-EINVAL && duty(&d,n,64)==-EINVAL);
 }
 printf("PASS matrix: %s rev=%d channels=%d duty=%d shared=%d shift=%d alt=%d gb=%d vectors=%d\n",
        name,rev,channels,duty8?8:7,shared,shift,alt,gb,vectors);
}

int main(void) {

''' + profile_calls + r'''
 mock_gigabyte=true;
 alternative_registers();
 legacy(true); legacy(false); conventional_edges(); native(other,0);
 g1();
 secondary(IT87_H2RAM_SF_G2,1,0,0);
 secondary(IT87_H2RAM_SF_G2,3,0,0);
 secondary(IT87_H2RAM_SF_G2,4,0,0);
 secondary(IT87_H2RAM_SF_G3,0,0,0);
 secondary(IT87_H2RAM_SF_G3,0,1,2);
 secondary(IT87_H2RAM_SF_G3,0,2,2);
 secondary(IT87_H2RAM_SF_G3,0,2,4);
 faults();
#if HAS_FAST_DUTY
 fast_duty_checks();
 v2_fast_faults();
#endif
 native(it8686,0); native(it8688,0); native(it8688,1); native(it8688,2);
 native(it8689,0); native(it8696,0); native(it8698,0);
 puts("PASS: G2 v1/v3/v4, G3, both extension profiles, seven native profiles, generic modern/legacy PWM, G1, rollback, shared ownership, resume, direct writes, and explicit configuration edits");
 return 0;
}
'''
with tempfile.TemporaryDirectory() as tmp:
    path = pathlib.Path(tmp)
    (path / "test.c").write_text(preamble + "\n".join(function(n) for n in names) + tests)
    subprocess.run(shlex.split(args.cc) + ["-std=c11", "-Wall", "-Wextra", "-Wno-sign-compare", "-Werror", "-g"] + (["-fsanitize=undefined", "-fno-sanitize-recover=all"] if args.sanitize else []) + ["-o", str(path / "test"), str(path / "test.c")], check=True)
    subprocess.run([str(path / "test")], check=True)
