"""Shared Modbus TCP transport used by Modbus-based plugins."""


#: Connects only to hosts in the home network, never to an online service
#: (``core/online_services``; checked by ``tests/nornwatt/test_online_services.py``).
HOME_NETWORK_ONLY = True
