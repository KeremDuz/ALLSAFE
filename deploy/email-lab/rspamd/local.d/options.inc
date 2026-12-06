# The lab has no outbound DNS requirement for scoring decisions to be correct; keep
# lookups short so an offline lab does not stall every scan.
dns {
  timeout = 2s;
  retransmits = 2;
}
